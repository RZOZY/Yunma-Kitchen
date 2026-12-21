"""雲妈小锅饭 Unified Admin Console UI (GGGateway Accounts/Dashboard minimalist pale-teal style + 2-mode theme).

Design principles:
- Single unified console (absorbs independent upstreams CRUD; eliminates split-brain dual admin UI).
- Authentic GGGateway patterns: Pool Summary GatewayCard + PoolHealth multi-segment bar,
  AccountCard grid with Pill Switches & recessed copyable email bars, centered EmptyState,
  6px tonal badges, DotStatusText, and tabular numerals.
- Strictly 2 theme modes (`浅色` / `深色`) shared via `ui_theme.py`.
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

ADMIN_ZY_HTML = (
    r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
<meta name="apple-mobile-web-app-capable" content="yes" />
<meta name="mobile-web-app-capable" content="yes" />
<meta name="apple-mobile-web-app-status-bar-style" content="default" />
<meta name="theme-color" content="#eef7f4" />
<title>雲妈小锅饭 · 管理控制台</title>
__FAVICON_LINK_HTML__
__THEME_BOOT_SCRIPT__
<style>
__THEME_SHARED_CSS__

  body { display: flex; min-height: 100vh; font-size: 14px; }

  /* Sidebar Rail */
  nav.sidebar {
    width: 220px; flex-shrink: 0; background: var(--side); border-right: 1px solid var(--outline-variant, var(--border));
    padding: 16px 12px; display: flex; flex-direction: column; gap: 4px;
    position: sticky; top: 0; height: 100vh; overflow-y: auto;
  }
  .logo-bar {
    display: flex; align-items: center; justify-content: center; gap: 10px; text-align: center;
    padding: 4px 8px 14px; border-bottom: 1px solid var(--border); margin-bottom: 6px;
  }
  .logo-left { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 8px; min-width: 0; text-align: center; }
  .logo-text { font-size: 1rem; font-weight: 700; letter-spacing: -0.01em; white-space: nowrap; }
  .nav-group {
    font-size: 0.72rem; font-weight: 600; letter-spacing: 0.04em;
    color: var(--muted); padding: 11px 10px 4px;
  }
  .nav-btn {
    appearance: none; width: 100%; text-align: left; position: relative; flex-shrink: 0;
    background: transparent; border: 0; color: var(--muted);
    height: 40px; padding: 0 12px 0 14px; border-radius: 10px; cursor: pointer;
    font-size: 0.87rem; font-weight: 500; line-height: 1; white-space: nowrap;
    display: flex; align-items: center; gap: 10px;
    transition: background .16s var(--ease-press, ease), color .16s ease, transform .12s var(--ease-press, ease);
    text-decoration: none;
  }
  .nav-btn::before {
    content: ""; position: absolute; left: 3px; top: 50%;
    width: 3px; height: 16px; margin-top: -8px; border-radius: 3px;
    background: var(--primary); opacity: 0; transform: scaleY(0.4);
    transition: opacity .18s ease, transform .2s var(--ease-press, ease);
  }
  .nav-btn:active { transform: scale(0.985); }
  .nav-btn.active::before { opacity: 1; transform: scaleY(1); }

  /* Monochrome inline glyphs (replaces colour emoji) */
  .ico {
    width: 15px; height: 15px; flex-shrink: 0; display: inline-block; vertical-align: -2.5px;
    stroke: currentColor; fill: none; stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round;
    margin-right: 4px;
  }
  .btn .ico { margin-right: 0; }
  .h-title > .ico { color: var(--primary-ink); margin-right: 0; }
  button > .ico:only-child { width: 16px; height: 16px; }

  /* Collapsible add-account section */
  .collapsible {
    display: grid; grid-template-rows: 0fr; opacity: 0;
    transition: grid-template-rows .28s var(--ease-press, ease), opacity .2s ease;
  }
  .collapsible-inner { min-height: 0; overflow: hidden; }
  .collapsible.open { grid-template-rows: 1fr; opacity: 1; }
  .nav-btn svg {
    width: 16px; height: 16px; stroke: currentColor; fill: none;
    stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round; flex-shrink: 0;
  }
  .nav-btn:hover { background: var(--surface-high); color: var(--text); }
  .nav-btn.active {
    background: var(--primary-soft); color: var(--primary-ink);
    border-color: transparent; font-weight: 600;
  }
  .side-foot {
    padding-top: 12px; align-items: center; border-top: 1px solid var(--border);
    display: flex; flex-direction: column; gap: 6px;
  }
  .side-foot .theme-seg { width: 100%; justify-content: space-between; }
  .side-foot .theme-seg button { flex: 1; justify-content: center; padding: 6px 4px; }

  /* Centered sidebar: brand / nav block (vertically centered) / footer */
  .nav-main { display: flex; flex-direction: column; gap: 4px; margin: auto 0; width: 100%; }
  .nav-group { text-align: center; padding-left: 0; padding-right: 0; }
  nav.sidebar .nav-btn { justify-content: center; align-items: center; text-align: center; padding: 0 16px; }
  .nav-btn:not(.active):not(:hover) { background: transparent; border: none; box-shadow: none; outline: none; }
  .nav-btn { border: none; outline: none; box-shadow: none; }
  .nav-btn.nav-btn:focus-visible { outline: none; box-shadow: 0 0 0 2px var(--primary-border); }

  /* ===== FlClash 服务状态 (Service Status) unified component ===== */
  .fc-svc { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
  .fc-svc-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
  .fc-svc-title { display: inline-flex; align-items: center; gap: 10px; font-size: 1rem; font-weight: 700; min-width: 0; }
  .fc-svc-iconbtn {
    appearance: none; width: 32px; height: 32px; border-radius: 50%; border: 0; padding: 0;
    background: var(--surface-high); color: var(--text); cursor: pointer; flex-shrink: 0;
    display: inline-flex; align-items: center; justify-content: center;
    transition: background .14s ease, color .14s ease, box-shadow .16s ease, transform .12s var(--ease-press, ease);
  }
  .fc-svc-iconbtn:hover { background: var(--surface-highest, var(--surface-high)); }
  .fc-svc-iconbtn:active { transform: scale(0.94); }
  .fc-svc-iconbtn:disabled { cursor: default; }
  .fc-svc-iconbtn svg { width: 16px; height: 16px; stroke: currentColor; fill: none; stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round; }
  .fc-svc-actions {
    display: inline-flex; align-items: center; gap: 2px; padding: 3px; border-radius: 999px;
    background: var(--surface-high); border: 1px solid var(--outline-variant, var(--border));
  }
  .fc-svc-actions .fc-svc-iconbtn { width: 30px; height: 30px; background: transparent; }
  .fc-svc-actions .fc-svc-iconbtn:hover { background: var(--surface); }
  .fc-svc-actions .fc-svc-iconbtn.on { background: var(--surface); color: var(--primary-ink); box-shadow: var(--shadow-seg, 0 3px 8px rgba(0,0,0,.12)); }
  .fc-svc-iconbtn.spinning { color: var(--primary-ink); }
  .fc-svc-iconbtn.spinning svg { animation: fcSvcSpin .9s linear infinite; }
  @keyframes fcSvcSpin { to { transform: rotate(360deg); } }
  .fc-svc-list {
    background: var(--surface); border: 1px solid var(--outline-variant, var(--border));
    border-radius: 16px; overflow: hidden;
  }
  .fc-svc-row {
    position: relative; display: flex; align-items: center; gap: 12px; width: 100%;
    appearance: none; border: 0; background: transparent; color: var(--text); font: inherit; text-align: left;
    padding: 10px 14px; cursor: pointer; transition: background .14s ease;
  }
  .fc-svc-row + .fc-svc-row::before {
    content: ""; position: absolute; top: 0; left: 66px; right: 0; height: 1px; background: var(--border);
  }
  .fc-svc-row:hover { background: var(--surface-low); }
  .fc-svc-row:active { background: var(--surface-high); }
  .fc-svc-row:focus-visible { outline: none; box-shadow: inset 0 0 0 2px var(--primary-border); }
  .fc-svc-row.mrow { cursor: default; }
  .fc-svc-row.mrow:hover, .fc-svc-row.mrow:active { background: transparent; }
  .fc-svc-row.off .fc-svc-logo, .fc-svc-row.off .fc-svc-name { opacity: 0.45; }
  .fc-svc-logo {
    position: relative; width: 40px; height: 40px; border-radius: 12px; flex-shrink: 0;
    background: var(--surface-high); color: var(--text);
    display: inline-flex; align-items: center; justify-content: center;
  }
  .fc-svc-logo svg { width: 20px; height: 20px; stroke: currentColor; fill: none; stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round; }
  .fc-svc-dot { position: absolute; right: -2px; bottom: -2px; width: 11px; height: 11px; border-radius: 50%; border: 2px solid var(--surface); }
  .fc-svc-dot.available { background: var(--ok); }
  .fc-svc-dot.restricted { background: var(--warn); }
  .fc-svc-dot.timeout, .fc-svc-dot.failed { background: var(--err); }
  .fc-svc-dot.pending { display: none; }
  .fc-svc-mid { flex: 1; min-width: 0; display: flex; flex-direction: column; justify-content: center; gap: 4px; }
  .fc-svc-name { font-size: 0.9rem; font-weight: 600; line-height: 1.2; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .fc-svc-sub { display: flex; align-items: center; gap: 6px; min-width: 0; font-size: 0.75rem; color: var(--muted); line-height: 1.2; }
  .fc-svc-region {
    flex-shrink: 0; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 0.66rem; font-weight: 700; letter-spacing: 0.04em; padding: 1px 6px; border-radius: 5px;
    background: var(--surface-high); color: var(--text); border: 1px solid var(--border);
  }
  .fc-svc-ip {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; color: var(--ok);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0;
  }
  .fc-svc-delay {
    flex-shrink: 0; min-width: 58px; display: inline-flex; align-items: center; justify-content: flex-end;
    font-size: 0.82rem; font-weight: 600; font-variant-numeric: tabular-nums; color: var(--text);
  }
  .fc-svc-delay.pending { color: var(--muted); font-weight: 500; }
  .fc-svc-delay.warn { color: var(--warn); }
  .fc-svc-delay.err { color: var(--err); }
  .fc-svc-spin {
    width: 14px; height: 14px; border-radius: 50%; border: 2px solid var(--border-strong);
    border-top-color: var(--primary); animation: fcSvcSpin .8s linear infinite;
  }
  .fc-svc-note { font-size: 0.76rem; color: var(--muted); padding: 0 4px; line-height: 1.5; }
  .fc-svc-note.warn { color: var(--warn); }
  .fc-svc-mbtns { display: inline-flex; align-items: center; gap: 4px; flex-shrink: 0; }
  .fc-svc-mbtns .fc-svc-iconbtn { width: 28px; height: 28px; }
  .fc-svc-mbtns .fc-svc-iconbtn:disabled { opacity: 0.35; }

  /* Main Content Area */
  main { flex: 1; min-width: 0; padding: 24px 28px 48px; max-width: 1440px; }
  .mobile-top { display: none; }
  .panel { display: none; }
  .panel.active { display: block; }

  .page-head {
    display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap;
    gap: 12px; margin-bottom: 16px;
  }
  .page-head h2 {
    margin: 0; font-size: 1.18rem; font-weight: 700; letter-spacing: -0.01em;
    display: flex; align-items: center; gap: 8px;
  }
  .card h3 {
    margin: 0 0 13px; font-size: 0.94rem; font-weight: 600;
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
  }
  .h-title { display: inline-flex; align-items: center; gap: 6px; }

  /* Grids & Centered KPI / Bucket Tiles */
  .grid-4 { display: grid; grid-template-columns: repeat(auto-fit, minmax(225px, 1fr)); gap: 11px; margin-bottom: 14px; }
  .grid-3 { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 11px; }
  .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(290px, 1fr)); gap: 13px; }
  .kpi {
    background: var(--surface-low); border: 1px solid var(--outline-variant, var(--border));
    border-radius: 16px; padding: 15px 14px;
    transition: border-color .16s ease, transform .16s var(--ease-press, ease);
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    text-align: center; gap: 5px; min-height: 96px; min-width: 0;
  }
  .kpi.surface { background: var(--surface); box-shadow: var(--shadow-card); }
  .kpi .lbl {
    color: var(--muted); font-size: 0.78rem; font-weight: 500;
    display: inline-flex; align-items: center; justify-content: center; gap: 5px;
    max-width: 100%; min-width: 0;
  }
  .kpi .kpi-title {
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 100%;
  }
  .kpi .val {
    font-size: 1.24rem; font-weight: 700; line-height: 1.25;
    font-variant-numeric: tabular-nums; max-width: 100%;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .kpi .kpi-sub {
    font-size: 0.75rem; color: var(--muted); line-height: 1.35;
    font-variant-numeric: tabular-nums; max-width: 100%;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .kpi .kpi-act { margin-top: 4px; display: flex; justify-content: center; }
  .bucket-card { min-height: 128px; gap: 7px; background: var(--surface); box-shadow: var(--shadow-card); }
  .bucket-card:hover { border-color: var(--primary-border); }
  .bucket-card .kpi-title { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.77rem; font-weight: 700; color: var(--text); }
  .bucket-card .val { font-size: 1.28rem; color: var(--primary-ink); }
  .bucket-card .val-unit { font-size: 0.78rem; font-weight: 500; color: var(--muted); margin-left: 2px; }
  .kpi-bar {
    width: 100%; height: 5px; border-radius: 999px; background: var(--track);
    overflow: hidden; margin-top: 3px;
  }
  .kpi-bar > span { display: block; height: 100%; border-radius: 999px; background: var(--primary); transition: width .25s ease; }

  /* Built-in FlClash 5-Module Workbench (Material Design 3) */
  .fc-subnav {
    display: inline-flex; align-items: center; gap: 2px; padding: 3px;
    border-radius: 999px; background: var(--surface-high); border: 1px solid var(--outline-variant, var(--border));
    margin-bottom: 16px; flex-wrap: wrap;
  }
  .fc-subtab {
    appearance: none; border: 1px solid transparent; background: transparent; color: var(--muted);
    padding: 7px 15px; border-radius: 999px; font-size: 0.83rem; font-weight: 600; cursor: pointer;
    display: inline-flex; align-items: center; gap: 6px; white-space: nowrap;
    transition: background .2s var(--ease-press, ease), color .2s ease, box-shadow .2s ease, transform .12s var(--ease-press, ease);
  }
  .fc-subtab:hover { color: var(--text); }
  .fc-subtab:active { transform: scale(0.97); }
  .fc-subtab.active {
    background: var(--surface); color: var(--primary-ink);
    box-shadow: var(--shadow-seg, 0 3px 8px rgba(0,0,0,.12));
  }
  html[data-theme-mode="dark"] .fc-subtab.active,
  html[data-theme-mode="dark"] .fc-seg3 button.active,
  html[data-theme-mode="dark"] .fc-view-seg button.active { background: var(--surface-highest, var(--surface)); }
  .fc-subpanel { display: none; }
  .fc-subpanel.active { display: block; }

  .fc-bento { display: grid; grid-template-columns: repeat(12, 1fr); gap: 12px; margin-bottom: 14px; }
  .fc-bento-card {
    background: var(--surface); border: 1px solid var(--outline-variant, var(--border)); border-radius: 18px;
    padding: 16px 18px; box-shadow: var(--shadow-card); min-width: 0;
    display: flex; flex-direction: column; justify-content: space-between; gap: 10px;
  }
  .fc-col-8 { grid-column: span 8; }
  .fc-col-6 { grid-column: span 6; }
  .fc-col-4 { grid-column: span 4; }
  .fc-col-12 { grid-column: span 12; }
  @media (max-width: 1024px) {
    .fc-col-8, .fc-col-6, .fc-col-4 { grid-column: span 12; }
  }
  .fc-card-head {
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
  }
  .fc-card-title { font-size: 0.84rem; font-weight: 700; color: var(--muted); display: inline-flex; align-items: center; gap: 6px; }
  .fc-wave-wrap {
    width: 100%; height: 112px; border-radius: 12px; background: var(--surface-low);
    border: 1px solid var(--border); overflow: hidden; position: relative;
  }
  .fc-wave-svg { width: 100%; height: 100%; display: block; }
  .fc-seg3 {
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 2px; padding: 3px;
    border-radius: 999px; background: var(--surface-high); border: 1px solid var(--outline-variant, var(--border));
  }
  .fc-seg3 button {
    appearance: none; border: 1px solid transparent; background: transparent; color: var(--muted);
    padding: 8px 6px; border-radius: 999px; font-size: 0.82rem; font-weight: 600; cursor: pointer; white-space: nowrap;
    transition: background .2s var(--ease-press, ease), color .2s ease, box-shadow .2s ease, transform .12s var(--ease-press, ease);
  }
  .fc-seg3 button:hover { color: var(--text); }
  .fc-seg3 button:active { transform: scale(0.97); }
  .fc-seg3 button.active {
    background: var(--surface); color: var(--primary-ink);
    box-shadow: var(--shadow-seg, 0 3px 8px rgba(0,0,0,.12));
  }
  .fc-probe-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr)); gap: 9px; }
  .fc-probe-tile {
    background: var(--surface-low); border: 1px solid var(--border); border-radius: 13px;
    padding: 10px 12px; text-align: center; display: flex; flex-direction: column; align-items: center; gap: 4px;
  }

  /* Proxies: True FlClash 2-Column Independent Vertical Accordion + Tab Mode */
  .fc-view-seg {
    display: inline-flex; align-items: center; padding: 3px; gap: 2px;
    border-radius: 999px; background: var(--surface-high); border: 1px solid var(--outline-variant, var(--border));
  }
  .fc-view-seg button {
    appearance: none; border: 1px solid transparent; background: transparent; color: var(--muted);
    padding: 5px 11px; border-radius: 999px; font-size: 0.77rem; font-weight: 600; cursor: pointer; white-space: nowrap;
    transition: background .2s var(--ease-press, ease), color .2s ease, box-shadow .2s ease, transform .12s var(--ease-press, ease);
  }
  .fc-view-seg button:hover { color: var(--text); }
  .fc-view-seg button:active { transform: scale(0.97); }
  .fc-view-seg button.active {
    background: var(--surface); color: var(--primary-ink);
    box-shadow: var(--shadow-seg, 0 3px 8px rgba(0,0,0,.12));
  }
  .fc-group-cols {
    display: flex; align-items: flex-start; gap: 14px;
  }
  .fc-group-col {
    flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 12px;
  }
  @media (max-width: 859px) {
    .fc-group-cols { flex-direction: column; align-items: stretch; width: 100%; }
    .fc-group-col { width: 100%; flex: 0 0 auto; }
    .fc-acc-card { width: 100%; }
  }
  .fc-acc-card {
    background: var(--surface); border: 1px solid var(--outline-variant, var(--border)); border-radius: 18px;
    box-shadow: var(--shadow-card); overflow: hidden;
    transition: border-color .16s ease, box-shadow .16s ease;
  }
  .fc-acc-card.expanded {
    border-color: var(--primary-border);
  }
  .fc-acc-head {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 12px 16px; cursor: pointer; user-select: none;
    transition: background .14s ease;
  }
  .fc-acc-head:hover { background: var(--surface-low); }
  .fc-acc-left { display: flex; align-items: center; gap: 12px; min-width: 0; flex: 1; }
  .fc-acc-icon {
    width: 40px; height: 40px; border-radius: 12px; flex-shrink: 0;
    background: var(--surface-high); color: var(--primary-ink);
    display: inline-flex; align-items: center; justify-content: center;
    font-size: 1.02rem; font-weight: 800; overflow: hidden; border: 1px solid var(--border);
  }
  .fc-acc-icon img { width: 24px; height: 24px; object-fit: contain; display: block; }
  .fc-acc-meta { min-width: 0; flex: 1; display: flex; flex-direction: column; gap: 2px; }
  .fc-acc-title {
    font-size: 0.94rem; font-weight: 700; color: var(--text);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .fc-acc-sub {
    font-size: 0.77rem; color: var(--muted);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .fc-acc-right { display: flex; align-items: center; gap: 7px; flex-shrink: 0; }
  .fc-acc-type { font-size: 0.76rem; color: var(--muted); font-weight: 500; white-space: nowrap; }
  .fc-circle-btn {
    appearance: none; width: 32px; height: 32px; border-radius: 50%; border: 1px solid var(--border);
    background: var(--surface-low); color: var(--muted); cursor: pointer; flex-shrink: 0;
    display: inline-flex; align-items: center; justify-content: center;
    transition: background .14s ease, color .14s ease, border-color .14s ease, transform .18s ease;
  }
  .fc-circle-btn:hover { background: var(--primary-soft); color: var(--primary-ink); border-color: var(--primary-border); }
  .fc-circle-btn svg { width: 15px; height: 15px; stroke: currentColor; fill: none; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
  .fc-acc-chevron { transition: transform .18s ease; }
  .fc-acc-card.expanded .fc-acc-chevron { transform: rotate(90deg); }
  .fc-acc-body {
    padding: 4px 14px 14px; border-top: 1px solid var(--border);
    background: var(--surface-low);
  }
  .fc-acc-nodes {
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 9px; margin-top: 10px;
  }
  @media (max-width: 560px) {
    .fc-acc-nodes { grid-template-columns: 1fr; }
  }
  .fc-group-bar {
    display: flex; align-items: center; gap: 7px; overflow-x: auto; padding-bottom: 6px; margin-bottom: 12px;
  }
  .fc-group-pill {
    appearance: none; border: 1.5px solid var(--border); background: var(--surface-low); color: var(--text);
    padding: 7px 12px; border-radius: 999px; cursor: pointer; white-space: nowrap;
    display: inline-flex; align-items: center; gap: 6px; font-size: 0.8rem; font-weight: 600;
    transition: border-color .15s ease, background .15s ease;
  }
  .fc-group-pill:hover { border-color: var(--primary-border); }
  .fc-group-pill.active { background: var(--primary-soft); border-color: var(--primary); color: var(--primary-ink); }
  .fc-toolbar {
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
    margin-bottom: 14px; padding: 10px 12px; border-radius: 16px;
    position: static;
    background: var(--glass-bg); -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); border: 1px solid var(--glass-border); box-shadow: inset 0 1px 0 var(--glass-rim), var(--shadow-glass, var(--shadow-pop));
  }
  .fc-node-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 9px; }
  .fc-node {
    background: var(--surface-low); border: 1px solid var(--outline-variant, var(--border)); border-radius: 14px;
    padding: 10px 12px; cursor: pointer; display: flex; flex-direction: column; gap: 6px;
    min-width: 0; transition: border-color .16s ease, background .16s ease, transform .16s var(--ease-press, ease), box-shadow .16s ease;
  }
  .fc-node:hover { border-color: var(--border-strong); background: var(--surface); transform: translateY(-1px); box-shadow: var(--shadow-card); }
  .fc-node:active { transform: scale(0.985); }
  .fc-node.selected { background: var(--primary-soft); border-color: var(--primary); }
  .fc-node.readonly { cursor: default; }
  .fc-node.flash-loc { box-shadow: 0 0 0 3px var(--primary); }
  .fc-node-top { display: flex; align-items: center; justify-content: space-between; gap: 6px; min-width: 0; }
  .fc-node-name {
    font-size: 0.83rem; font-weight: 600; color: var(--text); flex: 1; min-width: 0;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .fc-node-bot { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
  .fc-node-res { font-size: 0.72rem; color: var(--primary-ink); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .fc-ping-btn {
    appearance: none; border: 1px solid var(--border); background: var(--surface);
    color: var(--muted); width: 24px; height: 24px; border-radius: 999px; cursor: pointer;
    display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0;
    transition: color .14s ease, border-color .14s ease, background .14s ease;
  }
  .fc-ping-btn:hover { color: var(--primary-ink); border-color: var(--primary-border); background: var(--primary-soft); }
  .fc-ping-btn svg { width: 12px; height: 12px; stroke: currentColor; fill: none; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }

  /* Profiles Repository Grid */
  .fc-prof-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 12px; }
  .fc-prof-card {
    background: var(--surface); border: 1px solid var(--outline-variant, var(--border)); border-radius: 16px;
    padding: 15px 16px; box-shadow: var(--shadow-card); display: flex; flex-direction: column; gap: 10px;
    transition: border-color .16s ease;
  }
  .fc-prof-card.active { border-color: var(--primary-border); background: linear-gradient(160deg, var(--primary-soft), var(--surface-lowest, var(--surface)) 60%); }

  /* Connections Chain Pills & Logs Stream */
  .fc-chain { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; }
  .fc-chain-arrow { color: var(--muted); font-size: 0.72rem; }
  .fc-log-stream {
    background: var(--surface-low); border: 1px solid var(--border); border-radius: 14px;
    padding: 10px 12px; max-height: 520px; overflow: auto;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.77rem; line-height: 1.6;
  }
  .fc-log-line { display: flex; gap: 8px; padding: 2px 4px; border-bottom: 1px solid var(--border); align-items: baseline; }
  .fc-log-line:last-child { border-bottom: none; }
  .fc-lv-info { color: var(--info); font-weight: 700; }
  .fc-lv-warning, .fc-lv-warn { color: var(--warn); font-weight: 700; }
  .fc-lv-error { color: var(--err); font-weight: 700; }

  label.fld {
    display: flex; align-items: center; gap: 5px;
    font-size: 0.8rem; font-weight: 500; color: var(--muted); margin-bottom: 5px;
  }
  .row-flex { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .tok-sub { display: block; font-size: 0.72rem; color: var(--muted); margin-top: 2px; font-variant-numeric: tabular-nums; }

  /* GGGateway FunctionChoices Action Tiles */
  .hero-actions { display: grid; grid-template-columns: repeat(auto-fit, minmax(270px, 1fr)); gap: 12px; margin-bottom: 14px; }
  .hero-tile {
    background: var(--surface); border: 1px solid var(--border); border-radius: 15px; padding: 16px 18px;
    box-shadow: var(--shadow-card);
    display: flex; flex-direction: column; justify-content: space-between; gap: 12px;
  }
  .hero-tile.recommended {
    background: linear-gradient(180deg, var(--primary-soft), var(--surface) 78%);
    border-color: var(--primary-border);
  }
  .hero-tile strong { font-size: 0.92rem; font-weight: 600; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }

  /* GGGateway AccountCard Grid (Accounts.kt) */
  .acc-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 320px), 1fr)); gap: 12px; width: 100%; min-width: 0; }
  .acc-card {
    background: var(--surface); border: 1px solid var(--border); border-radius: 16px;
    padding: 15px 16px; box-shadow: var(--shadow-card);
    display: flex; flex-direction: column; gap: 10px;
    min-width: 0; max-width: 100%; box-sizing: border-box; overflow: hidden;
  }
  .acc-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-width: 0; }
  .acc-id-row { display: flex; align-items: center; gap: 7px; min-width: 0; flex: 1 1 0; }
  .acc-top .g-switch { flex-shrink: 0; }
  .acc-idx {
    width: 22px; height: 22px; border-radius: 7px; background: var(--surface-high);
    color: var(--muted); font-size: 0.74rem; font-weight: 700;
    display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0;
  }
  .acc-title { font-weight: 600; font-size: 0.94rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1 1 0; min-width: 0; }
  .acc-acts { display: flex; justify-content: flex-end; gap: 6px; flex-wrap: wrap; min-width: 0; }
  .email-pill {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    background: var(--surface-low); border: 1px solid var(--border);
    border-radius: 9px; padding: 7px 10px; font-size: 0.81rem; color: var(--muted);
    min-width: 0; max-width: 100%; box-sizing: border-box;
  }
  .email-pill svg { width: 14px; height: 14px; stroke: currentColor; fill: none; stroke-width: 1.75; flex-shrink: 0; }
  .email-pill .em-txt { flex: 1 1 0; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text); }
  .icon-btn {
    appearance: none; border: 0; background: transparent; color: var(--muted);
    padding: 3px 5px; border-radius: 6px; cursor: pointer; display: inline-flex; align-items: center;
  }
  .icon-btn:hover { background: var(--surface-high); color: var(--text); }
  .usage-strip {
    flex: 1; display: flex; align-items: center; justify-content: space-between; gap: 8px;
    background: var(--surface-low); border-radius: 9px; padding: 6.5px 10px;
    font-size: 0.79rem;
  }

  /* Divided List Rows (Independent Upstreams) */
  .up-row {
    position: relative;
    display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
    padding: 12px 2px; min-width: 0;
  }
  .up-row + .up-row::before {
    content: ""; position: absolute; top: 0; left: 14px; right: 0;
    height: 1px; background: var(--border);
  }
  .up-row:last-child { padding-bottom: 2px; }
  .up-row:first-child { padding-top: 2px; }

  /* Clean Hairline Tables */
  table { width: 100%; border-collapse: collapse; font-size: 0.83rem; font-variant-numeric: tabular-nums; }
  th, td { text-align: left; padding: 10px 10px; border-bottom: 1px solid var(--border); vertical-align: middle; }
  th.tc, td.tc { text-align: center; }
  td.nowrap { white-space: nowrap; }
  .row-flex.jc { justify-content: center; }
  tbody tr:last-child td { border-bottom: none; }
  tbody tr:hover td { background: var(--surface-low); }
  th { color: var(--muted); font-weight: 600; font-size: 0.77rem; white-space: nowrap; }

  /* ===== 四锅抽签调控面板 (prism_ui pill controls) ===== */
  .lot-ctl { display: flex; flex-direction: column; gap: 12px; margin-bottom: 14px; }
  .lot-ctl-row { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; min-width: 0; }
  .lot-ctl-lbl { flex-shrink: 0; width: 108px; font-size: 0.78rem; font-weight: 600; color: var(--muted); }
  .lot-ctl-body { flex: 1; min-width: 0; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .lot-ctl-body .lot-gap { flex: 1; min-width: 8px; }
  .lot-params { display: flex; flex-direction: column; gap: 12px; transition: opacity .2s ease, filter .2s ease; }
  .lot-params.dim { opacity: 0.38; filter: saturate(0.4); pointer-events: none; user-select: none; }
  .lot-notice {
    font-size: 0.8rem; line-height: 1.5; padding: 9px 12px; border-radius: 12px;
    background: var(--warn-soft); color: var(--warn); border: 1px solid var(--warn-soft);
  }
  .lot-pill {
    appearance: none; height: 30px; padding: 0 12px; border-radius: 999px; white-space: nowrap;
    border: 1px solid var(--outline-variant, var(--border)); background: var(--surface-low); color: var(--muted);
    font-size: 0.78rem; font-weight: 600; cursor: pointer; display: inline-flex; align-items: center; gap: 5px;
    transition: background .14s ease, color .14s ease, border-color .14s ease, transform .12s var(--ease-press, ease);
  }
  .lot-pill:hover { color: var(--text); background: var(--surface-high); }
  .lot-pill:active { transform: scale(0.97); }
  .lot-pill.active { background: var(--primary-soft); border-color: var(--primary-border); color: var(--primary-ink); }
  .lot-pill .ico { margin-right: 0; width: 13px; height: 13px; }
  .lot-chips { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; min-width: 0; }
  .lot-chip {
    display: inline-flex; align-items: center; height: 30px; border-radius: 999px; overflow: hidden;
    background: var(--primary-soft); color: var(--primary-ink); border: 1px solid var(--primary-border);
  }
  .lot-chip-main {
    appearance: none; border: 0; background: transparent; color: inherit; height: 100%;
    padding: 0 4px 0 11px; font-size: 0.78rem; font-weight: 600; cursor: pointer;
    display: inline-flex; align-items: center; gap: 5px; white-space: nowrap;
  }
  .lot-chip-main b { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-variant-numeric: tabular-nums; }
  .lot-chip-x {
    appearance: none; border: 0; background: transparent; color: inherit; width: 26px; height: 100%;
    cursor: pointer; font-size: 0.95rem; line-height: 1; padding: 0; opacity: 0.7;
    display: inline-flex; align-items: center; justify-content: center;
  }
  .lot-chip-x:hover:not(:disabled) { opacity: 1; background: var(--primary-border); }
  .lot-chip-x:disabled { opacity: 0.3; cursor: not-allowed; }
  .lot-chip-x svg { width: 14px; height: 14px; stroke: currentColor; fill: none; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
  .lot-chip.editing { background: var(--surface); border-color: var(--primary); gap: 6px; padding-left: 10px; font-size: 0.78rem; font-weight: 600; }
  .lot-chip.editing input[type="time"] {
    width: auto; height: 24px; padding: 0 6px; font-size: 0.78rem; border-radius: 8px;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  .lot-stepper {
    display: inline-flex; align-items: center; height: 30px; border-radius: 999px; overflow: hidden;
    border: 1px solid var(--border-strong); background: var(--surface-low);
  }
  .lot-stepper button {
    appearance: none; border: 0; background: transparent; width: 30px; height: 100%;
    cursor: pointer; color: var(--text); font-size: 1rem; line-height: 1; padding: 0;
  }
  .lot-stepper button:hover { background: var(--surface-high); }
  .lot-stepper input {
    width: 46px; height: 100%; border: 0; border-radius: 0; background: transparent; padding: 0;
    text-align: center; font-variant-numeric: tabular-nums; font-size: 0.8rem; font-weight: 600;
  }
  .lot-stepper input:focus { box-shadow: none; background: transparent; }
  .lot-stepper .unit { font-size: 0.72rem; color: var(--muted); padding-right: 8px; }
  .lot-adv summary {
    cursor: pointer; list-style: none; display: inline-flex; align-items: center; gap: 6px;
    font-size: 0.78rem; font-weight: 600; color: var(--muted); padding: 5px 12px; border-radius: 999px;
    background: var(--surface-low); border: 1px solid var(--outline-variant, var(--border));
  }
  .lot-adv summary::-webkit-details-marker { display: none; }
  .lot-adv summary svg { width: 13px; height: 13px; stroke: currentColor; fill: none; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; transition: transform .18s ease; }
  .lot-adv[open] summary { color: var(--primary-ink); border-color: var(--primary-border); }
  .lot-adv[open] summary svg { transform: rotate(90deg); }
  .lot-adv-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 10px; margin-top: 10px; }
  .lot-bonus-picker {
    display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: -4px 0 12px;
    padding: 10px 12px; border-radius: 14px; background: var(--primary-soft); border: 1px solid var(--primary-border);
  }
  .lot-bonus-picker .lbl { font-size: 0.78rem; font-weight: 600; color: var(--primary-ink); margin-right: 4px; }
  .lot-hint { font-size: 0.74rem; color: var(--muted); font-weight: 500; }
  .lot-win { min-height: 82px; padding: 11px 12px; }
  .lot-win.open { background: var(--primary-soft); border-color: var(--primary-border); }
  .lot-win .kpi-act { margin-top: 4px; }
  .lot-seed {
    width: 100%; margin-top: 6px; padding-top: 8px; border-top: 1px solid var(--border);
    display: flex; flex-direction: column; gap: 7px; text-align: left;
  }
  .lot-seed-row { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
  .lot-seed-row .k { display: flex; align-items: center; justify-content: space-between; font-size: 0.7rem; color: var(--muted); }
  .lot-seed-row code {
    font-size: 0.69rem; line-height: 1.45; word-break: break-all; padding: 5px 7px; border-radius: 8px;
    background: var(--surface-low); border: 1px solid var(--outline-variant, var(--border));
  }
  .lot-copy { appearance: none; border: 0; background: transparent; color: var(--primary-ink); font-size: 0.7rem; font-weight: 600; cursor: pointer; padding: 0 2px; }
  .lot-copy:hover { text-decoration: underline; }
  .lot-seed-sum { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 4px; text-align: center; }
  .lot-seed-sum div { background: var(--surface-low); border-radius: 8px; padding: 5px 2px; display: flex; flex-direction: column; gap: 1px; }
  .lot-seed-sum b { font-size: 0.86rem; font-variant-numeric: tabular-nums; }
  .lot-seed-sum span { font-size: 0.66rem; color: var(--muted); }

  /* Modals */
  html.modal-open, html.modal-open body,
  html:has(.modal-bg.open), html:has(.modal-bg.open) body {
    overflow: hidden !important; overscroll-behavior: none;
  }
  .modal-bg {
    position: fixed; inset: 0; background: var(--backdrop); backdrop-filter: blur(3px);
    display: none; align-items: flex-start; justify-content: center;
    padding: max(14px, env(safe-area-inset-top)) 12px max(14px, env(safe-area-inset-bottom));
    box-sizing: border-box;
    overflow-y: auto; -webkit-overflow-scrolling: touch; overscroll-behavior: contain;
    z-index: 300;
  }
  .modal-bg.open { display: flex; }
  .modal {
    width: 100%; max-width: 560px; margin: auto;
    max-height: calc(100vh - 28px);
    max-height: calc(100dvh - 28px - env(safe-area-inset-top) - env(safe-area-inset-bottom));
    overflow-y: auto; -webkit-overflow-scrolling: touch; overscroll-behavior: contain;
    box-sizing: border-box;
    background: var(--glass-bg); -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); border: 1px solid var(--glass-border); box-shadow: inset 0 1px 0 var(--glass-rim), var(--shadow-glass, var(--shadow-pop));
    border-radius: 22px; padding: 20px 22px;
  }
  .modal > h3 { margin: 0 0 14px; font-size: 1rem; display: flex; justify-content: space-between; align-items: center; gap: 8px; }
  .modal-grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
  .modal-grid-2 > * { min-width: 0; }
  @media (max-width: 640px) {
    .modal {
      padding: 16px 15px calc(18px + env(safe-area-inset-bottom));
      border-radius: 20px;
    }
    .modal > h3 {
      position: sticky; top: -16px; z-index: 2;
      margin: -16px -15px 12px; padding: 14px 15px 10px;
      background: var(--glass-bg);
      border-bottom: 1px solid var(--border);
    }
    .modal-grid-2 { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 10px; }
    .modal-grid-2 .fld { font-size: 0.72rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  }
  @media (max-width: 339px) {
    .modal-grid-2 { grid-template-columns: minmax(0, 1fr); }
  }

  pre.logbox {
    background: var(--surface-low); border: 1px solid var(--border); border-radius: 12px; padding: 13px;
    max-height: 390px; overflow: auto; font-size: 0.78rem; line-height: 1.55;
    color: var(--text); white-space: pre-wrap; margin: 0;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }

  @media (max-width: 820px) {
    body { flex-direction: column; }
    .mobile-top {
      display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
      padding: 10px 14px; background: var(--glass-bg); -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); border: 1px solid var(--glass-border); box-shadow: inset 0 1px 0 var(--glass-rim), var(--shadow-glass, var(--shadow-pop));
      border-width: 0 0 1px; border-radius: 0; position: sticky; top: 0; z-index: 40;
    }
    nav.sidebar {
      width: 100%; height: auto; position: static; flex-direction: row; overflow-x: auto;
      padding: 8px 12px; border-right: none; border-bottom: 1px solid var(--border); gap: 6px;
    }
    .logo-bar, .nav-group, .side-foot { display: none; }
    .nav-main { display: contents; }
    .nav-btn { width: auto; white-space: nowrap; height: 36px; padding: 0 12px; }
    .nav-btn::before { display: none; }
    main { padding: 16px 14px 40px; }
  }

  /* ==================== Liquid Glass (液态玻璃) unification ==================== */
  nav.sidebar {
    background: var(--liquid-sheen), var(--liquid-bg, var(--glass-bg));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border-right: 1px solid var(--glass-border);
    box-shadow: inset -1px 0 0 var(--liquid-edge-top), inset 0 1px 0 var(--glass-rim);
  }
  .fc-subnav, .fc-seg3, .fc-view-seg, .theme-seg, .seg-ctrl {
    background-image: var(--liquid-sheen);
    box-shadow: inset 0 1px 0 var(--liquid-edge-top), inset 0 -1px 0 var(--liquid-edge-bottom);
  }
  .fc-subtab.active, .fc-seg3 button.active, .fc-view-seg button.active { background-image: var(--liquid-sheen); }
  .fc-bento-card, .peer-card {
    background: var(--liquid-caustic), var(--liquid-sheen), var(--liquid-bg, var(--surface));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border: 1px solid var(--glass-border);
    box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-card);
  }

  /* ==================== Dual-active peer cluster card ==================== */
  .peer-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
  .peer-metric {
    background: var(--surface-low); border: 1px solid var(--outline-variant, var(--border)); border-radius: 14px;
    padding: 10px 12px; display: flex; flex-direction: column; gap: 3px; min-width: 0;
  }
  .peer-metric .k { font-size: 0.72rem; color: var(--muted); font-weight: 600; }
  .peer-metric .v { font-size: 0.95rem; font-weight: 700; font-variant-numeric: tabular-nums; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .peer-metric .v.mono { font-size: 0.82rem; }
  .peer-line { margin-top: 10px; font-size: 0.78rem; line-height: 1.5; color: var(--muted); word-break: break-word; }
  .peer-line.err { color: var(--err); background: var(--err-soft); border-radius: 10px; padding: 7px 10px; }
  @media (max-width: 900px) { .peer-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }

  /* ==================== Mobile portrait shell (<= 820px) ==================== */
  .adm-mob-top, .adm-mob-dock { display: none; }
  @media (max-width: 820px) {
    nav.sidebar, .mobile-top { display: none !important; }
    .adm-mob-top {
      display: flex; align-items: center; justify-content: space-between; gap: 10px;
      position: sticky; top: 0; z-index: 50;
      padding: calc(8px + env(safe-area-inset-top)) max(14px, env(safe-area-inset-right)) 8px max(14px, env(safe-area-inset-left));
      background: var(--liquid-sheen), var(--liquid-bg, var(--glass-bg));
      -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
      backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
      border-bottom: 1px solid var(--glass-border);
      box-shadow: inset 0 -1px 0 var(--liquid-edge-bottom), 0 6px 18px -12px rgba(0, 0, 0, 0.25);
    }
    .adm-mob-left { display: flex; align-items: center; gap: 9px; min-width: 0; }
    .adm-mob-left .brand-cat { width: 30px; height: 30px; border-radius: 9px; }
    .adm-mob-title { font-size: 0.98rem; font-weight: 700; letter-spacing: -0.01em; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .adm-mob-right { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }
    .adm-peer-dot { width: 10px; height: 10px; border-radius: 50%; background: var(--muted); opacity: 0.45; margin-right: 4px; transition: background .2s, box-shadow .2s; }
    .adm-peer-dot.ok { background: var(--ok); opacity: 1; box-shadow: 0 0 0 3px var(--ok-soft); }
    .adm-peer-dot.warn { background: var(--warn); opacity: 1; box-shadow: 0 0 0 3px var(--warn-soft); }
    .adm-peer-dot.err { background: var(--err); opacity: 1; box-shadow: 0 0 0 3px var(--err-soft); }
    .adm-icon-btn {
      appearance: none; width: 36px; height: 36px; border-radius: 50%; border: 0; padding: 0;
      background: var(--surface-high); color: var(--text); cursor: pointer;
      display: inline-flex; align-items: center; justify-content: center;
      transition: background .14s ease, transform .12s var(--ease-press, ease);
    }
    .adm-icon-btn:active { transform: scale(0.94); }
    .adm-icon-btn svg {
      width: 18px; height: 18px; stroke: currentColor; fill: none; stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round;
    }
    main, .main { padding: 14px 12px calc(92px + env(safe-area-inset-bottom)) !important; }
    .toast { left: 16px; right: 16px; text-align: center; bottom: calc(84px + env(safe-area-inset-bottom)); }
  }

  /* ==================== Mobile portrait ergonomics (<= 768px) ==================== */
  html, body { max-width: 100%; overflow-x: clip; }
  main { overflow-x: clip; }
  @media (max-width: 768px) {
    .grid-4, .grid-3 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .grid-2 { grid-template-columns: minmax(0, 1fr); }
    input, select, textarea { font-size: 16px !important; }
    .btn { min-height: 40px; }
    table { display: block; max-width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; }
    pre, pre.logbox, .code-bar { max-width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; }
    .page-head { gap: 8px; }
    .card h3 { align-items: flex-start; }
  }
  @media (max-width: 420px) {
    .grid-3 { grid-template-columns: minmax(0, 1fr); }
  }

  /* ==================== Admin 2FA & device security ==================== */
  .aas-head-badges { display: inline-flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .aas-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 12px; }
  .aas-sec {
    background: var(--surface-low); border: 1px solid var(--outline-variant, var(--border)); border-radius: 16px;
    padding: 14px; display: flex; flex-direction: column; gap: 10px; min-width: 0;
  }
  .aas-sec h4 { margin: 0; font-size: 0.86rem; font-weight: 700; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .aas-sec h4 .ico { color: var(--primary-ink); margin-right: 0; }
  .aas-sec .badge { font-size: 0.7rem; }
  .aas-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0; }
  .aas-row input { flex: 1; min-width: 150px; }
  .aas-note { font-size: 0.75rem; color: var(--muted); line-height: 1.5; }
  .aas-setup { display: flex; gap: 12px; flex-wrap: wrap; align-items: flex-start; padding-top: 4px; }
  .aas-qr {
    width: 168px; height: 168px; flex-shrink: 0; background: #fff; border-radius: 12px; padding: 8px;
    display: flex; align-items: center; justify-content: center; border: 1px solid var(--border);
  }
  .aas-qr svg { width: 100%; height: 100%; display: block; }
  .aas-setup-side { flex: 1; min-width: 180px; display: flex; flex-direction: column; gap: 8px; }
  .aas-secret {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.8rem; word-break: break-all;
    background: var(--surface); border: 1px solid var(--outline-variant, var(--border)); border-radius: 10px; padding: 7px 9px;
  }
  .aas-code, .su-code {
    height: 50px; text-align: center; font-size: 1.4rem; font-weight: 700; letter-spacing: 0.38em; padding: 0 0 0 0.38em;
    font-variant-numeric: tabular-nums; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; border-radius: 14px;
  }
  .aas-pk-list { display: flex; flex-direction: column; }
  .aas-pk-row { display: flex; align-items: center; gap: 10px; padding: 9px 0; min-width: 0; }
  .aas-pk-row + .aas-pk-row { border-top: 1px solid var(--border); }
  .aas-pk-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
  .aas-pk-name { font-size: 0.84rem; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .aas-pk-meta { font-size: 0.72rem; color: var(--muted); font-variant-numeric: tabular-nums; }
  .su-box { display: flex; flex-direction: column; gap: 10px; }
  .su-or { display: flex; align-items: center; gap: 10px; font-size: 0.74rem; color: var(--muted); }
  .su-or::before, .su-or::after { content: ""; flex: 1; height: 1px; background: var(--border); }
  .su-msg { font-size: 0.8rem; min-height: 18px; text-align: center; }
  .su-msg.err { color: var(--err); }
  .su-msg.ok { color: var(--ok); }
  #modalStepUp .modal { max-width: 420px; }
  #modalStepUp .btn { width: 100%; min-height: 44px; }

  /* ==================== Liquid Glass v2 (液态玻璃) — admin surfaces ==================== */
  nav.sidebar {
    background: var(--liquid-sheen), var(--liquid-bg-soft, var(--liquid-bg));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
  }
  .card, .kpi.surface, .bucket-card, .fc-bento-card, .fc-acc-card, .fc-prof-card, .hero-tile, .acc-card, .fc-svc-list, .peer-card {
    background: var(--liquid-sheen), var(--liquid-bg, var(--surface));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border-color: var(--glass-border);
    box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 1px 0 0 var(--liquid-edge-top), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-glass);
  }
  .card .fc-svc-list, .card .kpi, .card .bucket-card, .card .acc-card, .card .hero-tile, .fc-bento-card .fc-svc-list {
    -webkit-backdrop-filter: none; backdrop-filter: none;
    background: color-mix(in srgb, var(--surface-low) 55%, transparent);
    box-shadow: inset 0 1px 0 var(--liquid-edge-top), inset 0 -1px 0 var(--liquid-edge-bottom);
  }
  .kpi, .aas-sec, .peer-metric, .fc-probe-tile, .fc-node, .lot-calc-tile, .fc-wave-wrap {
    background: color-mix(in srgb, var(--surface-low) 55%, transparent);
    border-color: var(--glass-border);
  }
  .fc-node:hover { background: var(--liquid-sheen), var(--liquid-bg-strong, var(--surface)); }
  .fc-node.selected { background: var(--liquid-sheen), var(--primary-soft); }
  .fc-acc-card.expanded { border-color: var(--primary-border); }
  .fc-subnav, .fc-seg3, .fc-view-seg {
    background: var(--liquid-sheen), color-mix(in srgb, var(--surface-high) 62%, transparent);
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border-color: var(--glass-border);
  }
  .fc-subtab.active, .fc-seg3 button.active, .fc-view-seg button.active, .fc-svc-actions .fc-svc-iconbtn.on {
    background: var(--liquid-sheen), var(--liquid-bg-strong, var(--surface));
    box-shadow: inset 0 1px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-seg);
  }
  html[data-theme-mode="dark"] .fc-subtab.active,
  html[data-theme-mode="dark"] .fc-seg3 button.active,
  html[data-theme-mode="dark"] .fc-view-seg button.active { background: var(--liquid-sheen), color-mix(in srgb, var(--surface-highest) 78%, transparent); }
  .fc-svc-actions .fc-svc-iconbtn:hover, .lot-chip.editing { background: var(--liquid-bg-strong, var(--surface)); }
  .fc-ping-btn { background: var(--liquid-sheen), var(--liquid-bg-soft, var(--surface)); border-color: var(--glass-border); }
  .nav-btn.active { background: var(--liquid-sheen), var(--primary-soft); box-shadow: inset 0 1px 0 var(--glass-rim); }
  .nav-btn:active, .fc-subtab:active, .fc-node:active, .adm-dock-item:active { filter: brightness(1.04); }
  .aas-secret { background: color-mix(in srgb, var(--surface) 60%, transparent); }
  thead th { background: transparent; }

  /* Compact page action bar (titles live only in the sidebar) */
  .page-head { justify-content: flex-end; gap: 8px; margin-bottom: 12px; min-height: 0; }
  .page-head:empty { display: none; }
  .page-head .seg-ctrl { margin-right: auto; }

  /* ==================== Mobile overflow hardening (<= 768px) ==================== */
  @media (max-width: 768px) {
    main, .main, .panel, .card, .aas-grid, .aas-sec, .aas-row, .aas-head-badges, .page-head, .row-flex, .card h3 {
      min-width: 0; max-width: 100%; box-sizing: border-box;
    }
    .aas-grid, .grid-2, .lot-adv-grid, .peer-grid { grid-template-columns: minmax(0, 1fr); }
    .grid-4 > *, .grid-3 > *, .grid-2 > *, .aas-grid > * { min-width: 0; max-width: 100%; box-sizing: border-box; }
    .aas-row { flex-wrap: wrap; }
    .aas-row input { flex: 1 1 180px; width: 100%; min-width: 0; }
    .aas-row .btn { flex: 0 1 auto; }
    .aas-head-badges { flex-wrap: wrap; }
    input, select, textarea { max-width: 100%; box-sizing: border-box; }
    .page-head input[style*="width"], .page-head select[style*="width"],
    .card h3 input[style*="width"], .card h3 select[style*="width"] { width: 100% !important; flex: 1 1 160px; }
    .page-head, .row-flex, .card h3 { flex-wrap: wrap; }
    .page-head .seg-ctrl { margin-right: 0; flex: 1 1 100%; }
    .page-head .seg-ctrl button { flex: 1; }
    div[style*="overflow-x:auto"], div[style*="overflow-x: auto"] { max-width: 100%; overflow-x: auto; -webkit-overflow-scrolling: touch; }
    .aas-qr { width: 148px; height: 148px; }
  }

  /* FLClash 5 sub-tabs: single row, five equal columns on phones */
  @media (max-width: 768px) {
    .fc-subnav {
      display: grid !important;
      grid-template-columns: repeat(5, minmax(0, 1fr)) !important;
      width: 100%; max-width: 100%; box-sizing: border-box;
      gap: 2px; padding: 3px;
    }
    .fc-subnav .fc-subtab {
      min-width: 0; width: 100%; padding: 7px 2px;
      font-size: 12px; white-space: nowrap; text-align: center;
      overflow: hidden; text-overflow: ellipsis;
      justify-content: center;
    }
    .fc-subnav .fc-subtab svg { display: none; }
  }

  /* ==================== VPS监控: dual nodes + history chart ==================== */
  .dual-nodes-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 13px; margin-bottom: 14px; }
  .dual-nodes-grid > .card { margin-bottom: 0; min-width: 0; }
  .nd-card { display: flex; flex-direction: column; gap: 12px; }
  .nd-card.current { border-color: var(--primary-border); }
  .nd-card.offline { opacity: 0.78; }
  .nd-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; flex-wrap: wrap; min-width: 0; }
  .nd-title { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
  .nd-title b { font-size: 0.95rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .nd-badges { display: inline-flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .nd-off { color: var(--muted); }
  .nd-bars { display: flex; flex-direction: column; gap: 9px; }
  .nd-bar-top { display: flex; justify-content: space-between; gap: 8px; font-size: 0.78rem; margin-bottom: 4px; }
  .nd-bar-top span:first-child { color: var(--muted); font-weight: 600; }
  .nd-track { height: 7px; border-radius: 999px; background: var(--track); overflow: hidden; box-shadow: inset 0 1px 1px var(--liquid-edge-bottom); }
  .nd-fill {
    display: block; height: 100%; border-radius: 999px;
    background: linear-gradient(90deg, color-mix(in srgb, var(--primary) 70%, #fff), var(--primary));
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.35); transition: width .5s var(--ease-press, ease);
  }
  .nd-fill.warn { background: linear-gradient(90deg, color-mix(in srgb, var(--warn) 70%, #fff), var(--warn)); }
  .nd-fill.err { background: linear-gradient(90deg, color-mix(in srgb, var(--err) 70%, #fff), var(--err)); }
  .nd-sub { font-size: 0.7rem; color: var(--muted); margin-top: 3px; }
  .nd-meta { display: flex; flex-wrap: wrap; gap: 6px 16px; font-size: 0.78rem; color: var(--muted); }
  .nd-meta b { color: var(--text); }
  .nd-svcs { display: flex; flex-wrap: wrap; gap: 6px; }
  .nd-svc {
    display: inline-flex; align-items: center; gap: 5px; padding: 3px 9px; border-radius: 999px;
    font-size: 0.72rem; font-weight: 600; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    background: color-mix(in srgb, var(--surface-low) 60%, transparent); border: 1px solid var(--glass-border);
  }
  .nd-svc::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: var(--muted); }
  .nd-svc.ok { color: var(--ok); }
  .nd-svc.ok::before { background: var(--ok); box-shadow: 0 0 0 2px var(--ok-soft); }
  .nd-svc.err { color: var(--err); }
  .nd-svc.err::before { background: var(--err); box-shadow: 0 0 0 2px var(--err-soft); }
  .nd-svc.unknown { color: var(--muted); }
  .vh-ctrls { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .vh-legend { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px; margin-bottom: 8px; font-size: 0.76rem; }
  .vh-leg { display: inline-flex; align-items: center; gap: 6px; }
  .vh-leg i { width: 14px; height: 3px; border-radius: 2px; display: inline-block; }
  .vh-chart {
    width: 100%; min-height: 160px; border-radius: 14px; overflow: hidden;
    background: color-mix(in srgb, var(--surface-low) 50%, transparent); border: 1px solid var(--glass-border);
  }
  .vh-chart svg { width: 100%; height: auto; display: block; }
  .vh-grid { stroke: var(--border); stroke-width: 1; vector-effect: non-scaling-stroke; }
  .vh-axis { fill: var(--muted); font-size: 10px; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  .vh-empty { min-height: 200px; display: flex; align-items: center; justify-content: center; text-align: center; padding: 16px; font-size: 0.8rem; color: var(--muted); }
  .vh-summary { display: flex; flex-direction: column; gap: 6px; margin-top: 10px; }
  .vh-sum { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 16px; font-size: 0.76rem; color: var(--muted); }
  .vh-sum b { color: var(--text); }
  @media (max-width: 768px) {
    .dual-nodes-grid { grid-template-columns: minmax(0, 1fr); }
    .vh-ctrls { width: 100%; }
    .vh-ctrls .seg-ctrl { width: 100%; display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); }
    .vh-ctrls .seg-ctrl button { padding: 7px 4px; min-width: 0; overflow: hidden; text-overflow: ellipsis; }
    .vh-axis { font-size: 12px; }
    #opsLogsCard h3 .row-flex { width: 100%; }
    #opsLogsCard h3 select { flex: 1 1 130px; width: auto !important; min-width: 0; }
  }

  /* ==================== 社区成员：行选择 + 横向液态操作栏 ==================== */
  .du-cb-col { width: 38px; }
  input.du-cb { width: 16px; height: 16px; padding: 0; margin: 0; accent-color: var(--primary); cursor: pointer; vertical-align: middle; }
  #dcUsersTable tr.du-row { cursor: pointer; }
  #dcUsersTable tr.du-row:hover td { background: color-mix(in srgb, var(--primary-soft) 45%, transparent); }
  #dcUsersTable tr.du-row.selected td { background: var(--liquid-sheen), var(--primary-soft); }
  #dcUsersTable tr.du-row.selected td:first-child { box-shadow: inset 3px 0 0 var(--primary); }
  .du-action-bar {
    position: sticky; bottom: 10px; z-index: 6; margin-top: 10px;
    display: flex; align-items: center; justify-content: space-between; gap: 8px 12px; flex-wrap: wrap;
    padding: 9px 12px; border-radius: 16px;
    background: var(--liquid-sheen), var(--liquid-bg-strong, var(--glass-bg));
    -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
    border: 1px solid var(--glass-border);
    box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 1px 0 0 var(--liquid-edge-top), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-glass);
    transition: border-color .2s ease;
  }
  .du-action-bar.active { border-color: var(--primary-border); }
  .du-status { display: flex; align-items: center; gap: 8px; min-width: 0; font-size: 0.8rem; color: var(--muted); }
  .du-action-bar.active .du-status { color: var(--text); }
  .du-status b { color: var(--primary-ink); }
  .du-clear {
    appearance: none; border: 1px solid var(--glass-border); background: transparent; color: var(--muted);
    font-size: 0.72rem; font-weight: 600; padding: 2px 9px; border-radius: 999px; cursor: pointer;
  }
  .du-clear:hover { color: var(--err); border-color: var(--err); }
  .du-actions { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; min-width: 0; }
  .du-tier { display: inline-flex; align-items: center; gap: 4px; }
  .du-tier select { width: auto; min-width: 112px; height: 30px; padding: 0 8px; font-size: 0.78rem; border-radius: 999px; }
  .du-actions .btn:disabled, .du-tier select:disabled { opacity: 0.42; }
  @media (max-width: 820px) {
    .du-action-bar { bottom: calc(84px + env(safe-area-inset-bottom)); }
  }
  @media (max-width: 768px) {
    .du-actions { width: 100%; flex-wrap: nowrap; overflow-x: auto; -webkit-overflow-scrolling: touch; padding-bottom: 2px; }
    .du-actions > * { flex-shrink: 0; }
    .du-tier select { min-width: 120px; }
  }

  /* ==================== Mobile: appearance popover + 2-char grouped water-ripple dock ==================== */
  @media (max-width: 820px) {
    .adm-mob-top { flex-wrap: nowrap; }
    .adm-mob-left { flex: 1 1 auto; overflow: hidden; }
    .adm-mob-title { min-width: 0; }
    .adm-mob-right { position: relative; flex: 0 0 auto; flex-wrap: nowrap; }
    .adm-icon-btn { background: var(--liquid-sheen), var(--liquid-bg-soft, var(--surface-high)); border: 1px solid var(--glass-border); box-shadow: inset 0 1px 0.5px var(--glass-rim); }
    .adm-icon-btn.active { color: var(--primary-ink); background: var(--liquid-sheen), var(--primary-soft); border-color: var(--primary-border); }
    .adm-appear-pop {
      position: absolute; top: calc(100% + 10px); right: 0; z-index: 90;
      width: max-content; min-width: 220px; max-width: calc(100vw - 24px);
      display: flex; flex-direction: column; align-items: stretch; gap: 8px; padding: 12px; border-radius: 18px;
      background: var(--liquid-sheen), var(--liquid-bg-strong, var(--surface));
      -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
      border: 1px solid var(--glass-border);
      box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 1px 0 0 var(--liquid-edge-top), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-glass);
      animation: admAppearIn .18s var(--ease-press, ease);
    }
    .adm-appear-pop.hidden { display: none; }
    @keyframes admAppearIn { from { opacity: 0; transform: translateY(-4px) scale(0.98); } to { opacity: 1; transform: none; } }
    .adm-appear-lbl { font-size: 0.72rem; font-weight: 600; color: var(--muted); padding: 0 2px; }
    .adm-appear-pop .theme-seg { width: 100%; justify-content: space-between; }
    .adm-appear-pop .theme-seg button { flex: 1; justify-content: center; }
    .adm-appear-pop .accent-dots { justify-content: space-between; padding: 6px 10px; }
    .adm-appear-links { display: flex; gap: 8px; padding-top: 8px; border-top: 1px solid var(--border); }
    .adm-appear-links .btn { flex: 1; min-height: 36px; }

    .adm-mob-dock {
      display: flex; align-items: center; gap: 4px;
      position: fixed; left: 10px; right: 10px; bottom: calc(10px + env(safe-area-inset-bottom)); z-index: 70;
      padding: 5px; border-radius: 999px; overflow: hidden; isolation: isolate;
      background: var(--liquid-sheen), var(--liquid-bg, var(--glass-bg));
      -webkit-backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%); backdrop-filter: blur(var(--liquid-blur, 28px)) saturate(205%) contrast(104%);
      border: 1px solid var(--glass-border);
      box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 1px 0 0 var(--liquid-edge-top), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-glass);
    }
    .adm-dock-toggle {
      position: relative; z-index: 1; flex: 0 0 auto; appearance: none; cursor: pointer;
      width: 48px; height: 48px; border-radius: 999px; padding: 0;
      display: inline-flex; align-items: center; justify-content: center; color: var(--text);
      background: var(--liquid-sheen), var(--liquid-bg-soft, var(--surface-high));
      border: 1px solid var(--glass-border);
      box-shadow: inset 0 1px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom);
      transition: background .2s ease, color .2s ease, box-shadow .25s ease, transform .14s var(--ease-press, ease);
    }
    .adm-dock-toggle:active { transform: scale(0.93); }
    .adm-dock-toggle svg { margin: 0; width: 20px; height: 20px; stroke: currentColor; fill: none; stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round; overflow: visible; }
    .adm-dock-toggle svg path { transform-origin: 12px 12px; transition: opacity .22s ease, transform .3s cubic-bezier(0.22, 1.25, 0.36, 1); }
    .adm-dock-toggle .dt-x { opacity: 0; transform: rotate(-45deg) scale(0.6); }
    .adm-mob-dock.is-groups .adm-dock-toggle { color: var(--primary-ink); background: var(--liquid-sheen), var(--primary-soft); border-color: var(--primary-border); box-shadow: inset 0 1px 0.5px var(--glass-rim), 0 0 0 3px var(--primary-soft); }
    .adm-mob-dock.is-groups .adm-dock-toggle .dt-bars { opacity: 0; transform: scale(0.7); }
    .adm-mob-dock.is-groups .adm-dock-toggle .dt-x { opacity: 1; transform: none; }
    .adm-dock-slots { position: relative; z-index: 1; flex: 1 1 auto; min-width: 0; display: flex; align-items: stretch; gap: 3px; }
    .adm-dock-item {
      flex: 1 1 0; min-width: 0; appearance: none; border: 1px solid transparent; background: transparent; cursor: pointer;
      min-height: 48px; border-radius: 999px; padding: 0 4px; color: var(--muted);
      display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px;
      font-size: 0.68rem; font-weight: 600; white-space: nowrap;
      transition: background .2s ease, color .2s ease, box-shadow .2s ease, transform .14s var(--ease-press, ease);
    }
    .adm-dock-item span { max-width: 100%; overflow: hidden; text-overflow: ellipsis; }
    .adm-dock-item svg { width: 18px; height: 18px; stroke: currentColor; fill: none; stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round; }
    .adm-dock-item.group { font-size: 0.92rem; font-weight: 700; letter-spacing: 0.12em; padding-left: calc(4px + 0.12em); }
    .adm-dock-item:active { transform: scale(0.95); }
    .adm-dock-item.active {
      color: var(--primary-ink); border-color: var(--primary-border);
      background: var(--liquid-sheen), var(--primary-soft);
      box-shadow: inset 0 1.5px 0.5px var(--glass-rim), inset 0 -1px 0 var(--liquid-edge-bottom), var(--shadow-seg);
    }
    .adm-dock-item.leaving { animation: admDockOut .16s ease forwards; animation-delay: calc(var(--i, 0) * 30ms); pointer-events: none; }
    .adm-dock-slots.entering-groups .adm-dock-item { animation: admDockIn .38s cubic-bezier(0.22, 1.25, 0.36, 1) both; animation-delay: calc(var(--i, 0) * 35ms); }
    .adm-dock-slots.entering-tabs .adm-dock-item { animation: admDockIn .4s cubic-bezier(0.22, 1.25, 0.36, 1) both; animation-delay: calc(var(--i, 0) * 40ms); }
    @keyframes admDockOut { to { opacity: 0; transform: translateY(7px) scale(0.9); } }
    @keyframes admDockIn { from { opacity: 0; transform: translateY(9px) scale(0.84); } to { opacity: 1; transform: none; } }
    .dock-ripple {
      position: absolute; z-index: 0; border-radius: 50%; pointer-events: none;
      transform: translate(-50%, -50%) scale(0); opacity: 0.95;
      background: radial-gradient(circle, color-mix(in srgb, var(--primary) 28%, transparent) 0%, color-mix(in srgb, var(--primary) 14%, transparent) 36%, rgba(255, 255, 255, 0.22) 50%, color-mix(in srgb, var(--primary) 8%, transparent) 58%, transparent 68%);
      animation: dockRipple .72s cubic-bezier(0.2, 0.8, 0.2, 1) forwards;
    }
    @keyframes dockRipple { to { transform: translate(-50%, -50%) scale(1); opacity: 0; } }
    .du-action-bar { bottom: calc(80px + env(safe-area-inset-bottom)); }
  }
  @media (prefers-reduced-motion: reduce) {
    .adm-dock-item, .adm-dock-item.leaving, .adm-dock-slots.entering-groups .adm-dock-item, .adm-dock-slots.entering-tabs .adm-dock-item { animation: none !important; }
    .dock-ripple { display: none; }
    .adm-dock-toggle svg path { transition: opacity .1s linear; transform: none !important; }
  }

  /* FLClash test buttons: busy state */
  .fc-circle-btn.is-busy svg, .fc-ping-btn.is-busy svg { animation: fcSvcSpin .9s linear infinite; }
  .btn.is-busy { opacity: 0.8; cursor: progress; }

  /* ==================== 封禁：理由弹窗 + 风险黑名单封禁名单 ==================== */
  .du-head-stat { display: inline-flex; align-items: center; gap: 8px; font-size: 0.78rem; }
  .du-banned-pill, .bl-pill, .ban-pill {
    appearance: none; cursor: pointer; white-space: nowrap; border-radius: 999px;
    font-size: 0.76rem; font-weight: 600; padding: 4px 11px;
    border: 1px solid var(--glass-border); color: var(--muted);
    background: var(--liquid-sheen), color-mix(in srgb, var(--surface-low) 60%, transparent);
    box-shadow: inset 0 1px 0.5px var(--glass-rim);
    transition: background .16s ease, color .16s ease, border-color .16s ease, transform .12s var(--ease-press, ease);
  }
  .du-banned-pill { color: var(--err); border-color: color-mix(in srgb, var(--err) 35%, transparent); background: var(--liquid-sheen), var(--err-soft); }
  .du-banned-pill:hover { border-color: var(--err); }
  .bl-pill:hover, .ban-pill:hover { color: var(--text); }
  .bl-pill:active, .ban-pill:active, .du-banned-pill:active { transform: scale(0.96); }
  .bl-pill.active { color: var(--primary-ink); border-color: var(--primary-border); background: var(--liquid-sheen), var(--primary-soft); }
  .ban-pill.active { color: var(--err); border-color: var(--err); background: var(--liquid-sheen), var(--err-soft); }
  .bl-pills { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
  .bl-pills:empty { display: none; }
  #blBannedBox tr.bl-row { cursor: pointer; }
  #blBannedBox tr.bl-row:hover td { background: color-mix(in srgb, var(--err-soft) 50%, transparent); }
  #blBannedBox tr.bl-row.selected td { background: var(--liquid-sheen), var(--err-soft); }
  .bl-bulk {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-top: 10px;
    padding: 8px 12px; border-radius: 14px; font-size: 0.8rem; color: var(--muted);
    background: color-mix(in srgb, var(--surface-low) 55%, transparent); border: 1px solid var(--glass-border);
  }
  .ban-modal { max-width: 440px; }
  .ban-target { font-size: 0.84rem; color: var(--muted); margin-bottom: 12px; line-height: 1.5; }
  .ban-target b { color: var(--text); }
  .ban-pills { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }

  /* ==================== 账号蓄池：添加账号双卡对称居中 ==================== */
  #addAccountSection .hero-tile {
    display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 10px; text-align: center;
  }
  #addAccountSection .hero-tile > div { width: 100%; display: flex; flex-direction: column; align-items: center; }
  #addAccountSection .hero-tile strong { display: inline-flex; align-items: center; justify-content: center; gap: 6px; flex-wrap: wrap; }
  #addAccountSection .hero-tile .hero-sub { margin-top: 4px; text-align: center; }
  #addAccountSection .hero-tile .row-flex { justify-content: center; align-items: center; flex-wrap: wrap; }

  /* ==================== 手机端紧凑多列排版 (<= 768px) ==================== */
  @media (max-width: 768px) {
    #lotCtlCard > h3 { flex-direction: column; align-items: stretch; }
    #lotCtlCard > h3 > .row-flex { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; width: 100%; }
    #lotCtlCard > h3 > .row-flex .lot-hint { grid-column: 1 / -1; text-align: center; }
    #lotCtlCard > h3 > .row-flex .btn { width: 100%; justify-content: center; margin: 0; }
    .lot-ctl-row { flex-direction: column; align-items: stretch; gap: 8px; }
    .lot-ctl-lbl { width: auto; }
    .lot-ctl-body { flex-wrap: wrap; align-items: stretch; gap: 8px; }
    .lot-ctl-body .lot-gap { display: none; }
    .lot-ctl-body .fc-view-seg {
      flex: 1 1 100%; width: 100%; max-width: 100%; box-sizing: border-box;
      display: grid; grid-template-columns: 1fr 1fr;
    }
    .lot-ctl-body .fc-view-seg button { min-width: 0; text-align: center; }
    #lotTimeChips { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; width: 100%; flex: 1 1 100%; }
    #lotTimeChips .lot-chip { width: 100%; min-width: 0; justify-content: space-between; box-sizing: border-box; }
    #lotTimeChips .lot-chip-main { flex: 1 1 auto; min-width: 0; justify-content: flex-start; overflow: hidden; }
    .lot-ctl-body > .lot-pill { flex: 1 1 0; min-width: 0; justify-content: center; padding: 0 6px; }
    #lotPills_minutes, #lotPills_safety {
      display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 6px; width: 100%; flex: 1 1 100%;
    }
    #lotPills_alpha, #lotPills_pity, #lotPills_penalty {
      display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; width: 100%; flex: 1 1 100%;
    }
    .lot-chips .lot-pill { padding: 6px 2px; font-size: 12px; text-align: center; justify-content: center; white-space: nowrap; min-width: 0; height: auto; min-height: 32px; }
    .lot-stepper { width: 100%; flex: 1 1 100%; justify-content: space-between; box-sizing: border-box; }
    .lot-stepper input { flex: 1 1 auto; min-width: 0; }
    .lot-stepper .unit { white-space: nowrap; flex-shrink: 0; }
    .aas-row > input { flex: 1 1 100%; }
    .aas-row > .btn { flex: 1 1 0; min-width: 0; justify-content: center; }
    #addAccountSection .hero-tile .row-flex .btn { flex: 1 1 0; min-width: 0; justify-content: center; }
  }

  /* ==================== v1.0.6: 容量与调度卡片 + 验证状态提示 ==================== */
  .cap-card { margin-bottom: 14px; }
  .cap-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: nowrap; }
  .cap-body { margin-top: 12px; }
  .cap-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; min-width: 0; }
  .cap-grid > * { min-width: 0; max-width: 100%; box-sizing: border-box; }
  .cap-grid .fld { font-size: 0.74rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .cap-grid input, .cap-grid select { width: 100%; min-width: 0; max-width: 100%; box-sizing: border-box; }
  .cap-switch-row {
    grid-column: 1 / -1; display: flex; align-items: center; justify-content: space-between; gap: 10px;
    padding: 8px 11px; border-radius: 11px; border: 1px solid var(--border);
    background: color-mix(in srgb, var(--surface-low) 55%, transparent);
    min-width: 0; box-sizing: border-box;
  }
  .cap-switch-row span { font-size: 0.8rem; font-weight: 600; color: var(--text); }
  .cap-foot {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    margin-top: 10px; padding-top: 10px; border-top: 1px solid var(--border);
  }
  .cap-summary { font-size: 0.76rem; color: var(--muted); font-variant-numeric: tabular-nums; flex: 1 1 200px; min-width: 0; line-height: 1.45; }
  .maint-card { border-color: var(--glass-border); transition: border-color .2s ease, box-shadow .2s ease; }
  .maint-card.is-closed {
    border-color: color-mix(in srgb, var(--warn) 55%, transparent);
    box-shadow: inset 0 1.5px 0.5px var(--glass-rim), 0 0 0 1px color-mix(in srgb, var(--warn) 22%, transparent), var(--shadow-glass);
  }
  .maint-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin-bottom: 8px; }
  .maint-head-left { display: inline-flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .maint-head-right { display: inline-flex; align-items: center; gap: 10px; }
  .maint-sub { font-size: 0.76rem; color: var(--muted); line-height: 1.45; margin-bottom: 10px; }
  .acc-verify-hint {
    font-size: 0.73rem; color: var(--err); line-height: 1.4;
    padding: 5px 8px; border-radius: 8px;
    background: color-mix(in srgb, var(--err) 10%, transparent);
    border: 1px solid color-mix(in srgb, var(--err) 25%, transparent);
  }
  @media (max-width: 960px) {
    .cap-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  }
  @media (max-width: 768px) {
    .cap-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 10px; }
    .cap-foot { align-items: center; }
    .cap-foot .btn { flex-shrink: 0; }
  }

  /* ==================== Round 4: 账号双视图 / 模型额度 / 配额上限三档列表 ==================== */
  .acc-view-seg { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); width: 100%; max-width: 320px; margin: 0 auto 14px; }
  .acc-view-seg button { min-width: 0; justify-content: center; text-align: center; }
  .pq-head-bar { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin-bottom: 10px; }
  .pq-strat-sel { width: auto; max-width: 100%; min-width: 0; font-size: 0.82rem; }
  .pq-unused-bar {
    width: 100%; display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 8px 12px; margin-bottom: 10px; border-radius: 12px; cursor: pointer;
    border: 1px solid var(--glass-border); background: color-mix(in srgb, var(--surface-low) 58%, transparent);
    color: var(--muted); font: inherit; font-size: 0.8rem; font-weight: 600;
  }
  .pq-unused-bar:hover { color: var(--text); border-color: var(--primary-border); }
  .pq-list { display: flex; flex-direction: column; gap: 10px; min-width: 0; }
  .pq-row {
    border-radius: 14px; border: 1px solid var(--glass-border);
    background: color-mix(in srgb, var(--surface-low) 55%, transparent);
    overflow: hidden; min-width: 0; max-width: 100%; box-sizing: border-box;
    transition: border-color .16s ease;
  }
  .pq-row.expanded { border-color: var(--primary-border); }
  .pq-row-btn {
    appearance: none; border: 0; background: transparent; color: inherit; font: inherit;
    width: 100%; padding: 11px 13px; text-align: left; cursor: pointer;
    display: flex; flex-direction: column; gap: 8px; min-width: 0; box-sizing: border-box;
  }
  .pq-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-width: 0; }
  .pq-name { font-weight: 700; font-size: 0.86rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; flex: 1 1 0; }
  .pq-rem-wrap { display: inline-flex; align-items: center; gap: 6px; flex-shrink: 0; }
  .pq-rem { font-size: 0.8rem; font-weight: 700; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .pq-rem.ok { color: var(--primary-ink); }
  .pq-rem.warn { color: var(--warn); }
  .pq-rem.err { color: var(--err); }
  .pq-rem.dim { color: var(--muted); font-weight: 600; }
  .pq-chev { width: 15px; height: 15px; stroke: var(--muted); fill: none; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; transition: transform .18s ease; flex-shrink: 0; }
  .pq-row.expanded .pq-chev { transform: rotate(90deg); stroke: var(--primary-ink); }
  .pq-gauges { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; min-width: 0; }
  .pq-gauge { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
  .pq-g-lbl { display: flex; align-items: center; justify-content: space-between; gap: 6px; font-size: 0.72rem; color: var(--muted); font-variant-numeric: tabular-nums; }
  .pq-g-lbl b { color: var(--text); font-weight: 650; }
  .pq-track { height: 6px; border-radius: 999px; background: color-mix(in srgb, var(--text) 10%, transparent); overflow: hidden; }
  .pq-fill { height: 100%; border-radius: 999px; background: var(--primary); transition: width .25s ease; }
  .pq-fill.warn { background: var(--warn); }
  .pq-fill.err { background: var(--err); }
  .pq-detail {
    display: none; padding: 9px 13px 12px; border-top: 1px solid var(--border);
    background: color-mix(in srgb, var(--surface) 45%, transparent);
    flex-direction: column; gap: 6px; min-width: 0;
  }
  .pq-row.expanded .pq-detail { display: flex; }
  .pq-acc-row {
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
    font-size: 0.75rem; padding: 5px 8px; border-radius: 9px;
    background: color-mix(in srgb, var(--surface-low) 60%, transparent);
  }
  .pq-acc-left { display: flex; align-items: center; gap: 6px; min-width: 0; flex: 1 1 140px; overflow: hidden; }
  .pq-acc-email { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text); font-weight: 600; min-width: 0; }
  .pq-acc-stat { color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; flex-shrink: 0; }

  .tq-seg { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); width: 100%; max-width: 300px; margin-bottom: 10px; }
  .tq-seg button { min-width: 0; justify-content: center; text-align: center; }
  .tq-pool-stat { font-size: 0.78rem; color: var(--muted); margin-bottom: 4px; font-variant-numeric: tabular-nums; }
  .tq-sub-head { font-size: 0.76rem; font-weight: 700; color: var(--text); margin-bottom: 8px; }
  .tq-list {
    display: flex; flex-direction: column; border-radius: 14px; overflow: hidden;
    border: 1px solid var(--glass-border); background: color-mix(in srgb, var(--surface-low) 52%, transparent);
  }
  .tq-item + .tq-item { border-top: 1px solid var(--border); }
  .tq-row-btn {
    appearance: none; border: 0; background: transparent; color: inherit; font: inherit;
    width: 100%; padding: 11px 13px; text-align: left; cursor: pointer;
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    min-width: 0; box-sizing: border-box;
  }
  .tq-row-btn:hover { background: color-mix(in srgb, var(--surface) 42%, transparent); }
  .tq-main { display: flex; flex-direction: column; gap: 3px; min-width: 0; flex: 1 1 0; }
  .tq-name-line { display: flex; align-items: center; gap: 6px; min-width: 0; }
  .tq-dot { width: 7px; height: 7px; border-radius: 999px; background: var(--ok); flex-shrink: 0; }
  .tq-dot.off { background: var(--muted); opacity: 0.45; }
  .tq-name { font-size: 0.85rem; font-weight: 700; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .tq-val { font-size: 0.76rem; color: var(--muted); font-variant-numeric: tabular-nums; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .tq-val.na { opacity: 0.7; }
  .tq-arrow { width: 15px; height: 15px; stroke: var(--muted); fill: none; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; flex-shrink: 0; transition: transform .18s ease; }
  .tq-item.expanded .tq-arrow { transform: rotate(90deg); stroke: var(--primary-ink); }
  .tq-detail { display: none; padding: 0 13px 12px; flex-direction: column; gap: 8px; }
  .tq-item.expanded .tq-detail { display: flex; }
  .tq-meta-line { font-size: 0.73rem; color: var(--muted); display: flex; flex-wrap: wrap; gap: 4px 12px; }
  .tq-tier-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; }
  .tq-tier-box {
    padding: 6px 8px; border-radius: 9px; border: 1px solid var(--border);
    background: color-mix(in srgb, var(--surface) 58%, transparent); font-size: 0.73rem; min-width: 0;
  }
  .tq-tier-box .k { color: var(--muted); font-weight: 600; font-size: 0.68rem; }
  .tq-tier-box .v { color: var(--text); font-weight: 650; margin-top: 2px; font-variant-numeric: tabular-nums; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .imp-fmt-tips {
    font-size: 0.76rem; color: var(--muted); line-height: 1.6; padding: 8px 10px; margin-bottom: 10px;
    border-radius: 10px; border: 1px solid var(--border); background: color-mix(in srgb, var(--surface-low) 58%, transparent);
  }
  @media (max-width: 768px) {
    .acc-view-seg { max-width: 100%; margin: 0 auto 12px; }
    .tq-seg { max-width: 100%; }
    .pq-strat-sel { width: 100%; }
    .tq-tier-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 4px; }
    .tq-tier-box { padding: 5px 6px; font-size: 0.69rem; }
  }

  /* ==================== FLClash 代理 & 订阅 防越界 ==================== */
  @media (max-width: 768px) {
    /* passkey buttons */
    .aas-row > .btn { justify-content: center; text-align: center; padding: 6px 8px; }

    /* FLClash toolbar: search / sort / 3 actions / view mode */
    .fc-toolbar { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
    .fc-toolbar > .row-flex { display: contents; }
    #fcProxySearch { grid-column: 1 / -1; width: 100% !important; max-width: 100% !important; flex: 1 1 100%; box-sizing: border-box; }
    .fc-toolbar .fc-view-seg {
      grid-column: 1 / -1; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));
      width: 100%; max-width: 100%; box-sizing: border-box;
    }
    .fc-toolbar .fc-view-seg button { min-width: 0; text-align: center; justify-content: center; white-space: nowrap; }
    .fc-toolbar > .row-flex > .btn {
      width: 100%; min-width: 0; padding: 6px 4px; font-size: 11.5px; justify-content: center;
      white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    }
    .fc-toolbar > .row-flex > .btn .ico { width: 13px; height: 13px; flex-shrink: 0; }

    /* strategy-group accordion */
    #fcProxiesContainer, .fc-group-cols, .fc-group-col, .fc-acc-card, .fc-acc-head, .fc-acc-left, .fc-acc-meta, .fc-node-grid, .fc-group-bar {
      min-width: 0; max-width: 100%; box-sizing: border-box;
    }
    .fc-acc-card { overflow: hidden; }
    .fc-acc-head { gap: 8px; padding: 10px 12px; }
    .fc-acc-left { flex: 1 1 0; gap: 9px; overflow: hidden; }
    .fc-acc-icon { width: 34px; height: 34px; border-radius: 10px; }
    .fc-acc-title, .fc-acc-sub { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .fc-acc-right { flex-shrink: 0; gap: 5px; }
    .fc-acc-right .fc-circle-btn { width: 28px; height: 28px; }
    .fc-acc-type { font-size: 10.5px; padding: 2px 6px; border-radius: 999px; background: var(--surface-low); }
    .fc-node-grid { grid-template-columns: repeat(auto-fill, minmax(min(100%, 150px), 1fr)); }
    .fc-group-bar { overflow-x: auto; -webkit-overflow-scrolling: touch; }

    /* profiles */
    #fc-panel-profiles .card > h3 { flex-direction: column; align-items: stretch; }
    #fc-panel-profiles .fc-prof-actions { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; width: 100%; }
    #fc-panel-profiles .fc-prof-actions .btn { width: 100%; min-width: 0; justify-content: center; }
    .fc-prof-grid { grid-template-columns: minmax(0, 1fr); }
    .fc-prof-card { min-width: 0; max-width: 100%; overflow: hidden; box-sizing: border-box; }
    .fp-actions { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; width: 100%; }
    .fp-actions .btn { width: 100%; min-width: 0; justify-content: center; }
    .fp-actions .fp-activate { grid-column: 1 / -1; }
  }
  .fp-head { justify-content: space-between; flex-wrap: wrap; min-width: 0; gap: 6px; }
  .fp-name { font-size: 0.93rem; min-width: 0; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .fp-badges { gap: 5px; flex-wrap: wrap; }
  .fp-url { display: block; max-width: 100%; font-size: 0.73rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .fp-quota { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 4px; font-size: 0.76rem; }

  /* ==================== 主备容灾：徽章 / 热备组件 / 设为主站 ==================== */
  .badge.b-standby { background: color-mix(in srgb, var(--info) 14%, transparent); color: color-mix(in srgb, var(--info) 70%, var(--muted)); }
  .nd-svc.standby { color: color-mix(in srgb, var(--info) 70%, var(--muted)); }
  .nd-svc.standby::before { background: color-mix(in srgb, var(--info) 60%, var(--muted)); }
  .nd-actions { display: flex; justify-content: flex-end; }
  .nd-actions .nd-promote { min-height: 30px; }
</style>
</head>
<body>
<!-- ==================== Mobile portrait shell (<= 820px) ==================== -->
<header class="adm-mob-top">
  <div class="adm-mob-left">
    __BRAND_CAT_HTML__
    <span class="adm-mob-title" id="admMobTitle">账号蓄池</span>
  </div>
  <div class="adm-mob-right" id="admAppearWrap">
    <span class="adm-peer-dot" id="admMobPeerDot" title="双活集群状态读取中"></span>
    <button type="button" class="adm-icon-btn" id="admAppearBtn" title="外观设置" aria-label="外观设置" aria-haspopup="dialog" aria-expanded="false" aria-controls="admAppearPop" onclick="toggleAdmAppear()"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3a9 9 0 1 0 0 18c1.1 0 1.8-.8 1.8-1.7 0-.5-.2-.9-.5-1.2-.3-.3-.5-.7-.5-1.2 0-.9.8-1.7 1.7-1.7H16a5 5 0 0 0 5-5c0-4-4-7.2-9-7.2z"/><circle cx="7.5" cy="11.5" r="1.1"/><circle cx="10" cy="7.5" r="1.1"/><circle cx="14.5" cy="7.5" r="1.1"/></svg></button>
    <div class="adm-appear-pop hidden" id="admAppearPop" role="dialog" aria-label="外观设置">
      <div class="adm-appear-lbl">显示模式</div>
      __THEME_SWITCHER_HTML__
      <div class="adm-appear-lbl">主题色</div>
      __ACCENT_PICKER_HTML__
      <div class="adm-appear-links">
        <a class="btn btn-ghost btn-sm" href="/portal" target="_blank" rel="noopener">打开门户</a>
        <button type="button" class="btn btn-red btn-sm" onclick="logoutAdmin()">退出登录</button>
      </div>
    </div>
  </div>
</header>
<nav class="adm-mob-dock" id="admMobDock" aria-label="移动端导航">
  <button type="button" class="adm-dock-toggle" id="admDockToggle" aria-label="切换导航分组" aria-expanded="false" onclick="admDockToggle(event)"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path class="dt-bars" d="M4 6h16M4 12h16M4 18h16"/><path class="dt-x" d="M6 6l12 12M18 6L6 18"/></svg></button>
  <div class="adm-dock-slots" id="admDockSlots"></div>
</nav>

<div class="mobile-top">
  <div class="logo-left">
    __BRAND_CAT_HTML__
    <span class="logo-text">雲妈小锅饭</span>
  </div>
  __THEME_SWITCHER_HTML__
</div>

<nav class="sidebar" aria-label="主导航">
  <div class="logo-bar">
    <div class="logo-left">
      __BRAND_CAT_HTML__
      <div>
        <div class="logo-text">雲妈小锅饭</div>
        <div class="muted" style="font-size:0.72rem;">管理控制台</div>
      </div>
    </div>
  </div>

  <div class="nav-main">
  <button class="nav-btn active" id="nav-accounts" onclick="showTab('accounts', this)">
    <svg viewBox="0 0 24 24"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>
    <span>账号蓄池</span>
  </button>
  <button class="nav-btn" id="nav-keys" onclick="showTab('keys', this)">
    <svg viewBox="0 0 24 24"><circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6"/><path d="m15.5 7.5 3 3L22 7l-3-3"/></svg>
    <span>用户密钥</span>
  </button>
  <button class="nav-btn" id="nav-quotas" onclick="showTab('quotas', this)">
    <svg viewBox="0 0 24 24"><rect x="4" y="4" width="16" height="16" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 2v2M15 2v2M9 20v2M15 20v2M20 9h2M20 14h2M2 9h2M2 14h2"/></svg>
    <span>模型配额</span>
  </button>
  <button class="nav-btn" id="nav-settings" onclick="showTab('settings', this)">
    <svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1 7 17M17 7l2.1-2.1"/></svg>
    <span>站点设置</span>
  </button>
  <button class="nav-btn" id="nav-mihomo" title="内置 FlClash" onclick="showTab('mihomo', this)">
    <svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><path d="M2 12h20"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>
    <span>FLClash</span>
  </button>
  <button class="nav-btn" id="nav-monitor" onclick="showTab('monitor', this)">
    <svg viewBox="0 0 24 24"><path d="M3 3v18h18"/><path d="m19 9-5 5-4-4-3 3"/></svg>
    <span>VPS监控</span>
  </button>
  <button class="nav-btn" id="nav-logs" onclick="showTab('logs', this)">
    <svg viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M16 13H8M16 17H8M10 9H8"/></svg>
    <span>调用日志</span>
  </button>
  <button class="nav-btn" id="nav-audit" onclick="showTab('audit', this)">
    <svg viewBox="0 0 24 24"><rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 4V3h6v1"/><path d="m9 13 2 2 4-4"/></svg>
    <span>用户审计</span>
  </button>
  <button class="nav-btn" id="nav-blacklist" onclick="showTab('blacklist', this)">
    <svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="m5.6 5.6 12.8 12.8"/></svg>
    <span>风险黑名单</span>
  </button>
  <button class="nav-btn" id="nav-admin-security" onclick="showTab('admin-security', this)">
    <svg viewBox="0 0 24 24"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><rect x="9" y="10.5" width="6" height="5" rx="1"/><path d="M10.5 10.5V9a1.5 1.5 0 0 1 3 0v1.5"/></svg>
    <span>管理员后台</span>
  </button>
  </div>

  <div class="side-foot">
    __THEME_SWITCHER_HTML__
    <div style="display:flex;justify-content:center;padding:2px 0;">__ACCENT_PICKER_HTML__</div>
    <a class="nav-btn" href="/portal" target="_blank">
      <svg viewBox="0 0 24 24"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
      <span>打开小锅饭门户</span>
    </a>
    <button class="nav-btn" onclick="logoutAdmin()">
      <svg viewBox="0 0 24 24"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg>
      <span>退出登录</span>
    </button>
  </div>
</nav>

<main>
  <!-- ==================== 1. 上游账号池 ==================== -->
  <section id="tab-accounts" class="panel active">
    <div class="page-head">
      <div class="row-flex">
        <button class="btn btn-primary" type="button" id="addAccountToggle" aria-controls="addAccountSection" aria-expanded="true" onclick="toggleAddAccountSection()"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg><span id="addAccountToggleLbl">收起添加</span></button>
        <button class="btn btn-ghost" onclick="loadAccountsTab()">刷新</button>
      </div>
    </div>

    <!-- GGGateway Accounts 顶部号池健康总卡 -->
    <div class="card">
      <div class="row-flex" style="justify-content:space-between; align-items:center;">
        <div style="display:flex; align-items:baseline; gap:8px;">
          <span class="tnum" style="font-size:1.55rem; font-weight:700;" id="accAvailHero">0</span>
          <span class="muted tnum" id="accTotalHero">/ 0 可参与调度</span>
        </div>
        <span class="muted tnum" style="font-size:0.84rem;font-weight:600;" id="accTodayHero">今日 0 次</span>
      </div>
      <div class="pool-bar" id="accPoolBar" style="margin-top:11px;">
        <div class="pool-seg" style="width:100%; background:var(--track);"></div>
      </div>
    </div>

    <!-- v1.0.6 容量与调度可视化调控面板 -->
    <div class="card cap-card" id="poolCapCard">
      <div class="cap-head">
        <span class="h-title">容量与调度 <span class="tip" tabindex="0" data-tip="调控并发容量、换号策略与专号保护">?</span></span>
        <button class="btn btn-ghost btn-sm" type="button" id="capToggleBtn" aria-expanded="false" onclick="togglePoolCapacityCard()">展开</button>
      </div>
      <div class="cap-body hidden" id="poolCapBody">
        <div class="cap-grid">
          <div><label class="fld" for="cap_resident_workers">常驻 Worker</label><input id="cap_resident_workers" type="number" min="1" max="16" value="2" /></div>
          <div><label class="fld" for="cap_max_workers">峰值 Worker</label><input id="cap_max_workers" type="number" min="1" max="24" value="4" /></div>
          <div><label class="fld" for="cap_startup_concurrency">启动并发</label><input id="cap_startup_concurrency" type="number" min="1" max="8" value="2" /></div>
          <div><label class="fld" for="cap_per_account_concurrency">单号并发</label><input id="cap_per_account_concurrency" type="number" min="1" max="10" value="4" /></div>
          <div>
            <label class="fld" for="cap_strategy">调度策略</label>
            <select id="cap_strategy">
              <option value="per_model_round_robin">轮询</option>
              <option value="quota_balanced">配额均衡</option>
              <option value="least_used">最少调用</option>
              <option value="sticky">黏性优先</option>
            </select>
          </div>
          <div><label class="fld" for="cap_switch_max_retries">换号上限</label><input id="cap_switch_max_retries" type="number" min="1" max="10" value="3" /></div>
          <div>
            <label class="fld" for="cap_quota_exhausted_switch_limit">额度耗尽换号</label>
            <select id="cap_quota_exhausted_switch_limit">
              <option value="0">不限</option>
              <option value="1">1 次</option>
              <option value="3">3 次</option>
              <option value="5">5 次</option>
            </select>
          </div>
          <div>
            <label class="fld" for="cap_min_switch_interval_sec">换号间隔</label>
            <select id="cap_min_switch_interval_sec">
              <option value="0">关闭</option>
              <option value="1">1 秒</option>
              <option value="2">2 秒</option>
              <option value="5">5 秒</option>
            </select>
          </div>
          <div class="cap-switch-row">
            <span>Ultra 专号保护</span>
            <button type="button" role="switch" class="g-switch" id="cap_protect_ultra_tier" aria-checked="true"
              onclick="this.setAttribute('aria-checked', this.getAttribute('aria-checked') === 'true' ? 'false' : 'true')"></button>
          </div>
        </div>
      </div>
      <div class="cap-foot">
        <span class="cap-summary" id="poolCapSummary">最多同时处理 -- 路 · 可用 -- 号 · 在途 -- 路 · 指纹时区 Auto</span>
        <button class="btn btn-primary btn-sm" type="button" id="capSaveBtn" onclick="savePoolCapacity()">保存</button>
      </div>
    </div>

    <div id="addAccountSection" class="collapsible open"><div class="collapsible-inner">
    <div class="hero-actions">
      <div class="hero-tile recommended">
        <div>
          <strong>
            <span>本地抓号</span>
            <span class="badge b-primary">推荐</span>
            <span class="tip" tabindex="0" data-tip="一次下载 2 小时内可连续抓取多号">?</span>
          </strong>
          <div class="muted hero-sub">本机浏览器直登 · 支持通行密钥与多号连抓</div>
        </div>
        <div class="row-flex">
          <a class="btn btn-primary btn-sm" href="/__zy/admin/accounts/local-login-bat" onclick="toast('下载完成，双击 egg-relay-local-login.bat 登录即可')">下载抓号器 (.bat)</a>
          <button class="btn btn-ghost btn-sm" onclick="openModal('modalLocalGuide')">说明</button>
        </div>
      </div>

      <div class="hero-tile">
        <div>
          <strong>
            <span>导入 Cookie</span>
            <span class="tip" tabindex="0" data-tip="支持 JSON 数组、键值或请求头">?</span>
          </strong>
          <div class="muted hero-sub">手工兜底 · 自动探测多号与档位</div>
        </div>
        <div class="row-flex">
          <button class="btn btn-tonal btn-sm" onclick="openModal('modalImportAcc')">导入 Cookie</button>
        </div>
      </div>
    </div>
    </div></div>

    <div class="seg-ctrl acc-view-seg" role="tablist" aria-label="模型与账号视图">
      <button type="button" class="active" id="accSegQuota" role="tab" aria-selected="true" onclick="setAccountsView('quota')">模型额度</button>
      <button type="button" id="accSegList" role="tab" aria-selected="false" onclick="setAccountsView('accounts')">账号</button>
    </div>

    <div id="accountsViewQuota">
      <div class="card">
        <div class="pq-head-bar">
          <span class="h-title">全池模型额度 <span class="tip" tabindex="0" data-tip="点模型行展开单账号分摊明细">?</span></span>
          <select id="rotatorStrategySel" class="pq-strat-sel" aria-label="调度策略" onchange="saveStrategy()">
            <option value="quota_balanced">比例均衡（推荐）</option>
            <option value="per_model_round_robin">分模型轮询</option>
            <option value="least_used">最少使用</option>
            <option value="sticky">粘性优先</option>
          </select>
        </div>
        <button type="button" class="pq-unused-bar hidden" id="pqUnusedBar" onclick="toggleUnusedQuotaModels()">
          <span id="pqUnusedLbl">收起未使用的模型</span>
          <span id="pqUnusedArrow">▾</span>
        </button>
        <div id="matrixTable" class="pq-list"></div>
      </div>
    </div>

    <div id="accountsViewList" class="hidden">
    <div class="sec-head">
      <span class="sec-title">已入库账号 <span class="tip" tabindex="0" data-tip="Pro/Ultra 混放，按剩余比例调度">?</span></span>
      <span class="muted tnum" id="accCountLabel"></span>
    </div>
    <div id="accountsContainer"></div>
    </div>
  </section>

  <!-- ==================== 2. 用户与密钥 ==================== -->
  <section id="tab-keys" class="panel">
    <div class="page-head">
      <div class="row-flex">
        <button class="btn btn-primary" onclick="openKeyModal(null)">签发密钥</button>
        <button class="btn btn-ghost" onclick="loadKeysTab()">刷新</button>
      </div>
    </div>

    <div class="card">
      <h3>
        <span class="h-title">社区成员 <span class="tip" tabindex="0" data-tip="一号一账本，重置 Key 不清今日用量">?</span></span>
        <span class="du-head-stat" id="duHeadStat"></span>
      </h3>
      <div style="overflow-x:auto;"><table id="dcUsersTable"></table></div>
      <div class="du-action-bar" id="duActionBar" role="toolbar" aria-label="社区成员操作">
        <div class="du-status">
          <span id="duSelText">点击上方成员行或勾选框进行操作</span>
          <button type="button" class="du-clear hidden" id="duClearBtn" onclick="duClearSelection()">清空</button>
        </div>
        <div class="du-actions">
          <button type="button" class="btn btn-tonal btn-sm" data-du-act onclick="duBatch('extend')" title="手动续满一个饭票周期并恢复在群状态">续期</button>
          <button type="button" class="btn btn-tonal btn-sm" data-du-act onclick="duBatch('reverify')" title="使用加密 OAuth Token 向 Discord 立即复核">复核</button>
          <span class="du-tier">
            <select id="duBatchTierSel" aria-label="目标档位" data-du-act></select>
            <button type="button" class="btn btn-ghost btn-sm" data-du-act onclick="duBatch('set_tier')">改档位</button>
          </span>
          <button type="button" class="btn btn-ghost btn-sm" data-du-act onclick="duBatch('clear_ua_flags')">清告警</button>
          <button type="button" class="btn btn-ghost btn-sm" data-du-act onclick="duBatch('reset_key')">重置Key</button>
          <button type="button" class="btn btn-red btn-sm" data-du-act onclick="duBatch('ban')">封禁</button>
          <button type="button" class="btn btn-ghost btn-sm" data-du-act data-du-single onclick="duEditSingle()" title="仅选中 1 人时可用">编辑配额</button>
        </div>
      </div>
    </div>

    <div class="card">
      <h3>
        <span class="h-title">全部密钥 <span class="tip" tabindex="0" data-tip="拨动开关启停 Key 或切换隐私隔离">?</span></span>
      </h3>
      <div style="overflow-x:auto;"><table id="allKeysTable"></table></div>
    </div>
  </section>

  <!-- ==================== 3. 模型与配额 ==================== -->
  <section id="tab-quotas" class="panel">
    <div class="page-head">
      <div class="row-flex">
        <button class="btn btn-tonal" onclick="loadModelsTab()">同步实时模型</button>
      </div>
    </div>

    <!-- 四锅调控 -->
    <div class="card" id="lotCtlCard">
      <h3>
        <span class="h-title"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 11h16v3a6 6 0 0 1-6 6h-4a6 6 0 0 1-6-6z"/><path d="M2 11h20M9 7c0-1 1-1 1-2M14 7c0-1 1-1 1-2"/></svg>四锅调控 <span class="tip" tabindex="0" data-tip="北京时间开窗报名，关窗按权重公平开奖">?</span></span>
        <div class="row-flex">
          <span class="lot-hint hidden" id="lotSettleHint">当前无正在报名的锅次</span>
          <button class="btn btn-tonal btn-sm" type="button" id="lotBonusBtn" aria-expanded="false" aria-controls="lotBonusPicker" onclick="toggleLotBonusPicker()"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M13 2 4 14h7l-1 8 9-12h-7z"/></svg>临时加锅</button>
          <button class="btn btn-ghost btn-sm" type="button" id="lotSettleBtn" onclick="settleLotteryNow()"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="4"/><path d="M8 8h.01M16 8h.01M12 12h.01M8 16h.01M16 16h.01"/></svg>立即开奖</button>
          <button class="btn btn-ghost btn-sm" onclick="openGrantDirectModal()"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 8a2 2 0 0 0 2-2h14a2 2 0 0 0 2 2v2a2 2 0 0 0 0 4v2a2 2 0 0 0-2 2H5a2 2 0 0 0-2-2v-2a2 2 0 0 0 0-4z"/><path d="M13 6v12"/></svg>直发饭票</button>
          <button class="btn btn-primary btn-sm" onclick="saveLotteryConfig()">保存配置</button>
        </div>
      </h3>
      <div class="lot-bonus-picker hidden" id="lotBonusPicker">
        <span class="lbl">临时加锅 · 时长</span>
        <button type="button" class="lot-pill" onclick="openBonusLotteryWindow(15)">15m</button>
        <button type="button" class="lot-pill active" onclick="openBonusLotteryWindow(30)">30m</button>
        <button type="button" class="lot-pill" onclick="openBonusLotteryWindow(45)">45m</button>
        <button type="button" class="lot-pill" onclick="openBonusLotteryWindow(60)">60m</button>
        <span class="lot-gap" style="flex:1;"></span>
        <button type="button" class="btn btn-ghost btn-sm" onclick="toggleLotBonusPicker(false)">取消</button>
      </div>

      <div class="lot-ctl">
        <div class="lot-ctl-row">
          <span class="lot-ctl-lbl">抽签模式</span>
          <div class="lot-ctl-body">
            <div class="fc-view-seg" role="group" aria-label="抽签模式">
              <button type="button" id="lotModeOnBtn" class="active" onclick="setLotMode(true)">四锅摇号</button>
              <button type="button" id="lotModeOffBtn" onclick="setLotMode(false)">固定直扣</button>
            </div>
            <input type="hidden" id="lot_enabled" value="1" />
            <span class="lot-gap"></span>
            <span class="muted tnum" id="lotAdminStatusSummary" style="font-size:0.79rem;">同步中...</span>
          </div>
        </div>
        <div class="lot-notice hidden" id="lotFixedNotice">当前为固定日额直扣模式，保存后立即按各模型池默认日额生效</div>

        <div class="lot-params" id="lotParamsSection">
          <div class="lot-ctl-row">
            <span class="lot-ctl-lbl">开窗时刻</span>
            <div class="lot-ctl-body">
              <div class="lot-chips" id="lotTimeChips"></div>
              <input type="hidden" id="lot_window_times_bjt" value="16:00,20:00,00:00,10:00" />
              <span class="lot-gap"></span>
              <button type="button" class="lot-pill" onclick="addLotTime()">+ 加一锅</button>
              <button type="button" class="lot-pill" onclick="applyLotTimePreset('16:00,20:00,00:00,10:00')">默认四锅</button>
              <button type="button" class="lot-pill" onclick="applyLotTimePreset('09:00,14:00,19:00,23:00')">均衡四锅</button>
            </div>
          </div>
          <div class="lot-ctl-row">
            <span class="lot-ctl-lbl">开窗时长</span>
            <div class="lot-ctl-body">
              <div class="lot-chips" id="lotPills_minutes"></div>
              <div class="lot-stepper" title="自定义分钟数 (5~180)">
                <button type="button" aria-label="减少 5 分钟" onclick="stepLotMinutes(-5)">&minus;</button>
                <input id="lot_window_minutes" type="number" min="5" max="180" value="30" oninput="syncLotUi()" />
                <span class="unit">分钟</span>
                <button type="button" aria-label="增加 5 分钟" onclick="stepLotMinutes(5)">+</button>
              </div>
            </div>
          </div>
          <div class="lot-ctl-row">
            <span class="lot-ctl-lbl">投放比例</span>
            <div class="lot-ctl-body"><div class="lot-chips" id="lotPills_safety"></div></div>
          </div>
          <div class="lot-ctl-row">
            <span class="lot-ctl-lbl">权重系数</span>
            <div class="lot-ctl-body"><div class="lot-chips" id="lotPills_alpha"></div></div>
          </div>
          <div class="lot-ctl-row">
            <span class="lot-ctl-lbl">保底倍率</span>
            <div class="lot-ctl-body"><div class="lot-chips" id="lotPills_pity"></div></div>
          </div>
          <div class="lot-ctl-row">
            <span class="lot-ctl-lbl">惩罚衰减</span>
            <div class="lot-ctl-body"><div class="lot-chips" id="lotPills_penalty"></div></div>
          </div>
          <details class="lot-adv">
            <summary><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>高级微调</summary>
            <div class="lot-adv-grid">
              <div>
                <label class="fld">号池安全投放系数 (0.1~1.0)</label>
                <input id="lot_pool_safety_ratio" type="number" step="0.05" min="0.1" max="1" value="1.0" oninput="syncLotUi()" />
              </div>
              <div>
                <label class="fld">反比权重指数 alpha</label>
                <input id="lot_weight_alpha" type="number" step="0.1" min="0" max="5" value="1.2" oninput="syncLotUi()" />
              </div>
              <div>
                <label class="fld">连黑保底倍率 (每锅)</label>
                <input id="lot_pity_multiplier" type="number" step="0.05" min="1" max="3" value="1.25" oninput="syncLotUi()" />
              </div>
              <div>
                <label class="fld">每层 DEBUFF 权重系数</label>
                <input id="lot_penalty_factor" type="number" step="0.05" min="0.1" max="1" value="0.5" oninput="syncLotUi()" />
              </div>
            </div>
          </details>
        </div>
      </div>
      <div class="grid-4" id="lotAdminWindowsGrid" style="margin-bottom:0;"></div>
    </div>

    <div class="card">
      <h3>
        <span class="h-title">模型池配置 <span class="tip" tabindex="0" data-tip="点卡片调整起申区间、总池与默认日额">?</span></span>
        <button class="btn btn-tonal btn-sm" onclick="openModal('modalBucket')">新增模型池</button>
      </h3>
      <div class="grid-4" id="bucketsGrid" style="margin-bottom:0;"></div>
    </div>

    <div class="card">
      <h3>
        <span class="h-title">今日摇号明细</span>
        <span class="muted tnum" id="lotActivityCounts">0 报名 · 0 中签</span>
      </h3>
      <div style="margin-bottom:14px;">
        <div class="muted" style="font-size:0.78rem;margin-bottom:6px;font-weight:600;">本轮 / 今日报名队列</div>
        <div style="overflow-x:auto;"><table id="lotAppsTable"></table></div>
      </div>
      <div>
        <div class="muted" style="font-size:0.78rem;margin-bottom:6px;font-weight:600;">今日已发放饭票</div>
        <div style="overflow-x:auto;"><table id="lotGrantsTable"></table></div>
      </div>
    </div>

    <div class="card">
      <h3>
        <span class="h-title">配额上限 <span class="tip" tabindex="0" data-tip="点模型行查看思考档位与三档对照">?</span></span>
        <span class="badge b-primary" id="liveModelCountBadge">正在同步...</span>
      </h3>
      <div class="seg-ctrl tq-seg" role="tablist" aria-label="订阅档位">
        <button type="button" id="tqSegFree" role="tab" aria-selected="false" onclick="setTierRefTab('free')">Free</button>
        <button type="button" id="tqSegPro" class="active" role="tab" aria-selected="true" onclick="setTierRefTab('pro')">Pro</button>
        <button type="button" id="tqSegUltra" role="tab" aria-selected="false" onclick="setTierRefTab('ultra')">Ultra</button>
      </div>
      <div class="tq-pool-stat" id="tqPoolStat">当前号池：读取中...</div>
      <div class="tq-sub-head" id="tqSubHead">Pro · 0 个模型</div>
      <div id="tierRefTable" class="tq-list"></div>
    </div>

    <!-- 外部上游 -->
    <div class="card">
      <h3>
        <span class="h-title">外部上游 <span class="tip" tabindex="0" data-tip="按模型前缀路由到外部兼容上游">?</span></span>
        <button class="btn btn-tonal btn-sm" onclick="openUpstreamModal()">新增上游</button>
      </h3>
      <div id="upstreamsBox" class="muted">加载中...</div>
    </div>
  </section>

  <!-- ==================== 4. 内置 FlClash 五大模块工作台 ==================== -->
  <section id="tab-mihomo" class="panel">
    <div class="fc-subnav" role="tablist" aria-label="FlClash 模块导航">
      <button type="button" class="fc-subtab active" id="fc-sub-dashboard" onclick="switchFcSubTab('dashboard')">仪表盘</button>
      <button type="button" class="fc-subtab" id="fc-sub-proxies" onclick="switchFcSubTab('proxies')">代理</button>
      <button type="button" class="fc-subtab" id="fc-sub-profiles" onclick="switchFcSubTab('profiles')">配置</button>
      <button type="button" class="fc-subtab" id="fc-sub-connections" onclick="switchFcSubTab('connections')">连接</button>
      <button type="button" class="fc-subtab" id="fc-sub-logs" onclick="switchFcSubTab('logs')">日志</button>
    </div>

    <!-- 4.1 仪表盘 (Dashboard) -->
    <div id="fc-panel-dashboard" class="fc-subpanel active">
      <div class="fc-bento">
        <!-- 实时网速波形卡 -->
        <div class="fc-bento-card fc-col-8">
          <div class="fc-card-head">
            <span class="fc-card-title">实时网速波形</span>
            <div class="row-flex tnum" style="font-size:0.84rem;font-weight:700;">
              <span style="color:var(--primary-ink);" id="fcDashDown">↓ 0 B/s</span>
              <span style="color:var(--info);" id="fcDashUp">↑ 0 B/s</span>
            </div>
          </div>
          <div class="fc-wave-wrap" id="fcSpeedWaveBox">
            <svg class="fc-wave-svg" viewBox="0 0 600 112" preserveAspectRatio="none"></svg>
          </div>
          <div class="muted tnum" style="font-size:0.75rem;display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;">
            <span id="fcDashTotals">累计 ↓ 0 B / ↑ 0 B</span>
            <span>每 2.5 秒自动静默采样</span>
          </div>
        </div>

        <!-- 内核状态 -->
        <div class="fc-bento-card fc-col-4">
          <div class="fc-card-head">
            <span class="fc-card-title">内核状态</span>
            <span class="dot-st dot-err" id="fcDashReachDot">未启动</span>
          </div>
          <div style="display:flex;flex-direction:column;gap:4px;font-size:0.8rem;">
            <div style="display:flex;justify-content:space-between;gap:8px;"><span class="muted">内核版本</span><b class="mono" id="fcDashVersion">--</b></div>
            <div style="display:flex;justify-content:space-between;gap:8px;"><span class="muted">本机端口</span><span class="mono" id="fcDashPort">--</span></div>
            <div style="display:flex;justify-content:space-between;gap:8px;"><span class="muted">激活配置</span><span id="fcDashProfile" style="max-width:170px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">--</span></div>
          </div>
        </div>

        <!-- 当前出站与落地节点 -->
        <div class="fc-bento-card fc-col-6">
          <div class="fc-card-head">
            <span class="fc-card-title">当前落地节点</span>
            <span class="badge b-primary mono" id="fcDashPrimaryGrp">--</span>
          </div>
          <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;">
            <div style="min-width:0;flex:1;">
              <div style="font-size:1.12rem;font-weight:800;color:var(--primary-ink);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" id="fcDashLandingNode">--</div>
              <div class="muted" style="font-size:0.78rem;margin-top:3px;" id="fcDashLandingSub">--</div>
            </div>
            <div id="fcDashLandingDelay"><span class="badge b-dim">--</span></div>
          </div>
        </div>

        <!-- 内存占用与活跃连接 -->
        <div class="fc-bento-card fc-col-6">
          <div class="fc-card-head">
            <span class="fc-card-title">内存与连接</span>
            <button class="btn btn-red btn-sm" type="button" onclick="closeAllFcConnections()">断开重置长连接</button>
          </div>
          <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;">
            <div>
              <div class="tnum" style="font-size:1.15rem;font-weight:800;" id="fcDashMem">0 MB</div>
              <div class="muted tnum" style="font-size:0.78rem;margin-top:2px;" id="fcDashConnCnt">0 条活跃连接</div>
            </div>
            <div style="width:180px;height:42px;border-radius:10px;background:var(--surface-low);border:1px solid var(--border);overflow:hidden;" id="fcMemSparkBox"></div>
          </div>
        </div>

        <!-- FlClash 服务状态 (统一组件：仪表盘 + 弹窗共用) -->
        <div class="fc-bento-card fc-col-12">
          <div id="fcSvcDash" class="fc-svc-host"></div>
        </div>
      </div>
    </div>

    <!-- 4.2 代理 (Proxies) -->
    <div id="fc-panel-proxies" class="fc-subpanel">
      <div class="fc-toolbar">
        <div class="row-flex" style="flex:1;min-width:220px;">
          <input id="fcProxySearch" placeholder="搜索策略组或节点名称 / 协议..." style="max-width:250px;" oninput="renderFcProxies()" />
          <div class="fc-view-seg" role="group" aria-label="节点排序">
            <button type="button" id="fcSortDefaultBtn" class="active" onclick="setFcProxySort('default')">默认排序</button>
            <button type="button" id="fcSortDelayBtn" onclick="setFcProxySort('delay')">延迟升序</button>
          </div>
        </div>
        <div class="row-flex">
          <button class="btn btn-tonal btn-sm" type="button" id="fcAllDelayBtn" onclick="testFcAllDelay()" title="对全部策略组与节点并发测速"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M13 2 4 14h7l-1 8 9-12h-7z"/></svg>总代理测速</button>
          <button class="btn btn-ghost btn-sm" type="button" id="fcHideTimeoutBtn" onclick="toggleFcHideTimeout()">隐藏超时：关</button>
          <button class="btn btn-ghost btn-sm" type="button" id="fcToggleAllAccBtn" onclick="toggleFcAllAccordions()">全部展开</button>
          <div class="fc-view-seg" role="group" aria-label="代理视图模式">
            <button type="button" id="fcViewListBtn" class="active" onclick="setFcProxyViewMode('list')">列表折叠</button>
            <button type="button" id="fcViewTabBtn" onclick="setFcProxyViewMode('tab')">标签切换</button>
          </div>
        </div>
      </div>
      <div class="fc-group-bar hidden" id="fcGroupBar"></div>
      <div id="fcProxiesContainer"></div>
    </div>

    <!-- 4.3 配置 (Profiles) -->
    <div id="fc-panel-profiles" class="fc-subpanel">
      <div class="card">
        <h3>
          <span class="h-title">订阅配置</span>
          <div class="row-flex fc-prof-actions">
            <button class="btn btn-primary btn-sm" type="button" onclick="openFcUrlProfileModal()">新增订阅</button>
            <button class="btn btn-tonal btn-sm" type="button" onclick="openFcYamlProfileModal()">导入 YAML</button>
            <button class="btn btn-ghost btn-sm" type="button" onclick="refreshAllFcProfiles()">更新全部</button>
            <button class="btn btn-ghost btn-sm" type="button" onclick="openFcOverrideModal()">分流覆写</button>
          </div>
        </h3>
        <div class="fc-prof-grid" id="fcProfilesGrid">
          <div class="muted">加载配置仓库中...</div>
        </div>
      </div>
    </div>

    <!-- 4.4 连接 (Connections) -->
    <div id="fc-panel-connections" class="fc-subpanel">
      <div class="card">
        <h3>
          <span class="h-title">活跃连接</span>
          <div class="row-flex">
            <input id="fcConnSearch" placeholder="按域名 / 规则 / 节点过滤..." style="width:220px;" oninput="loadFcConnections()" />
            <button class="btn btn-ghost btn-sm" type="button" id="fcConnPauseBtn" onclick="toggleFcConnPause()">暂停刷新</button>
            <button class="btn btn-red btn-sm" type="button" onclick="closeAllFcConnections()">一键全断</button>
          </div>
        </h3>
        <div class="muted tnum" id="fcConnMeta" style="margin-bottom:10px;font-size:0.8rem;">0 条活跃连接</div>
        <div style="overflow-x:auto;"><table id="fcConnsTable"></table></div>
      </div>
    </div>

    <!-- 4.5 日志 (Logs) -->
    <div id="fc-panel-logs" class="fc-subpanel">
      <div class="card">
        <h3>
          <span class="h-title">内核日志</span>
          <div class="row-flex">
            <button class="btn btn-tonal btn-sm" type="button" data-fclv="all" onclick="setFcLogLevel('all')">全部</button>
            <button class="btn btn-ghost btn-sm" type="button" data-fclv="info" onclick="setFcLogLevel('info')">Info</button>
            <button class="btn btn-ghost btn-sm" type="button" data-fclv="warning" onclick="setFcLogLevel('warning')">Warning</button>
            <button class="btn btn-ghost btn-sm" type="button" data-fclv="error" onclick="setFcLogLevel('error')">Error</button>
            <input id="fcLogSearch" placeholder="搜索日志关键词..." style="width:190px;" oninput="loadFcLogs()" />
            <button class="btn btn-red btn-sm" type="button" onclick="clearFcLogs()">清空</button>
          </div>
        </h3>
        <div class="fc-log-stream" id="fcLogsStream">加载中...</div>
      </div>
    </div>
  </section>

  <!-- ==================== 5. 概览与监控 ==================== -->
  <section id="tab-monitor" class="panel">
    <div class="page-head">
      <button class="btn btn-ghost" onclick="loadMonitorTab()">刷新数据</button>
    </div>

    <div class="card peer-card" id="peerClusterCard">
      <h3>
        <span class="h-title"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="2" y="4" width="8" height="16" rx="2"/><rect x="14" y="4" width="8" height="16" rx="2"/><path d="M10 9h4M14 15h-4"/><path d="m12.5 7.5 1.5 1.5-1.5 1.5M11.5 13.5 10 15l1.5 1.5"/></svg>主备容灾集群 <span class="tip" tabindex="0" data-tip="主备节点状态与双向同步">?</span></span>
        <span class="badge b-dim" id="peerHealthBadge">读取中...</span>
      </h3>
      <div id="peerClusterBody"><div class="muted" style="font-size:0.8rem;">正在读取集群状态...</div></div>
    </div>

    <!-- 双机实时资源与组件状态 -->
    <div class="dual-nodes-grid" id="dualNodesGrid"><div class="card"><div class="muted" style="font-size:0.8rem;">正在读取双机节点状态...</div></div></div>

    <!-- 7 天历史压力曲线 -->
    <div class="card" id="vpsHistoryCard">
      <h3>
        <span class="h-title"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 3v18h18"/><path d="M7 15c2-4 3.5-6 5-6s2.5 3 4 3 2.5-3 4-5"/></svg>负载趋势 <span class="tip" tabindex="0" data-tip="双机资源与请求趋势历史，后端最多保留 7 天采样。">?</span></span>
        <div class="vh-ctrls">
          <div class="seg-ctrl" role="tablist" aria-label="时间跨度" id="vhRangeSeg">
            <button type="button" data-vh-range="1h" onclick="setVpsHistRange('1h')">1 小时</button>
            <button type="button" data-vh-range="24h" class="active" onclick="setVpsHistRange('24h')">24 小时</button>
            <button type="button" data-vh-range="7d" onclick="setVpsHistRange('7d')">7 天</button>
          </div>
          <div class="seg-ctrl" role="tablist" aria-label="指标" id="vhMetricSeg">
            <button type="button" data-vh-metric="cpu" class="active" onclick="setVpsHistMetric('cpu')">CPU 负载</button>
            <button type="button" data-vh-metric="mem" onclick="setVpsHistMetric('mem')">内存占用</button>
            <button type="button" data-vh-metric="net" onclick="setVpsHistMetric('net')">网络吞吐</button>
            <button type="button" data-vh-metric="req" onclick="setVpsHistMetric('req')">请求趋势</button>
          </div>
        </div>
      </h3>
      <div class="vh-legend" id="vhLegend"></div>
      <div class="vh-chart" id="vhChart"><div class="vh-empty">正在读取历史数据...</div></div>
      <div class="vh-summary" id="vhSummary"></div>
    </div>

    <div class="grid-4" id="vpsKpis"></div>

    <div class="card">
      <h3>组件运行状态</h3>
      <div class="grid-4" id="svcHealth" style="margin-bottom:0;"></div>
    </div>

    <div class="card" id="opsLogsCard">
      <h3>
        <span class="h-title">组件运行日志 <span class="tip" tabindex="0" data-tip="实时拉取各核心组件尾部日志，并可一键重启对应服务。">?</span></span>
        <div class="row-flex">
          <select id="logNodeSel" style="width:130px;" onchange="loadCompLog()" aria-label="日志节点">
            <option value="">当前节点</option>
          </select>
          <select id="logCompSel" style="width:150px;" onchange="loadCompLog()">
            <option value="gateway">gateway</option>
            <option value="aistudio">aistudio-api</option>
            <option value="mihomo">mihomo</option>
            <option value="cloudflared">cloudflared</option>
            <option value="cloudflared_peer">cloudflared-peer</option>
            <option value="watchdog">watchdog</option>
          </select>
          <button class="btn btn-ghost btn-sm" onclick="loadCompLog()">刷新</button>
          <button class="btn btn-red btn-sm" onclick="restartComp()">重启服务</button>
        </div>
      </h3>
      <pre class="logbox" id="compLogBox">加载中...</pre>
    </div>
  </section>

  <!-- ==================== 6. 调用日志 ==================== -->
  <section id="tab-logs" class="panel">
    <div class="page-head">
      <div class="row-flex">
        <input id="logSearch" placeholder="按 Key / 模型 / 状态搜索..." style="width:230px;" onkeydown="if(event.key==='Enter')loadLogsTab()" />
        <button class="btn btn-tonal" onclick="loadLogsTab()">搜索</button>
      </div>
    </div>
    <div class="card">
      <div style="overflow-x:auto;"><table id="logsTable"></table></div>
    </div>
  </section>

  <!-- ==================== 8. 用户审计 ==================== -->
  <section id="tab-audit" class="panel">
    <div class="page-head">
      <div class="seg-ctrl" role="tablist" aria-label="用户审计视图">
        <button type="button" class="active" id="auditSegAppeals" role="tab" aria-selected="true" onclick="setAuditView('appeals')">申诉工单</button>
        <button type="button" id="auditSegPenalty" role="tab" aria-selected="false" onclick="setAuditView('penalty')">违规调控</button>
      </div>
      <button class="btn btn-ghost btn-sm" type="button" onclick="loadSecurityTab()">刷新</button>
    </div>

    <div class="card" id="auditAppealsView">
      <h3>
        <span class="h-title"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.5 5h13l3.5 7v6a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2v-6z"/></svg>申诉工单 <span class="tip" tabindex="0" data-tip="审批 DEBUFF 申诉：清零、减层或驳回">?</span></span>
        <div class="row-flex">
          <select id="appealFilterSel" style="width:130px;" onchange="loadAppealsList()">
            <option value="pending">仅待审核</option>
            <option value="all">全部历史申诉</option>
          </select>
          <span class="badge b-warn tnum" id="secPendingAppealsBadge">0 待审</span>
        </div>
      </h3>
      <div id="secAppealsBox"></div>
    </div>

    <div class="card hidden" id="auditPenaltyView">
      <h3>
        <span class="h-title"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>违规调控 <span class="tip" tabindex="0" data-tip="带 DEBUFF 或被冻结申领的成员">?</span></span>
      </h3>
      <div style="overflow-x:auto;"><table id="secPenalizedTable"></table></div>
    </div>
  </section>

  <!-- ==================== 9. 风险黑名单 ==================== -->
  <section id="tab-blacklist" class="panel">
    <div class="page-head">
      <button class="btn btn-ghost btn-sm" type="button" onclick="loadSecurityTab()">刷新</button>
    </div>

    <div class="card" id="blBannedCard">
      <h3>
        <span class="h-title">封禁名单 <span class="tip" tabindex="0" data-tip="封禁成员自动归档，可按理由筛选解封">?</span></span>
        <span class="muted tnum" id="blBannedCount">0 人</span>
      </h3>
      <div class="bl-pills" id="blReasonPills"></div>
      <div id="blBannedBox"></div>
      <div class="bl-bulk" id="blBulkBar">
        <span id="blSelText">勾选成员后可批量解封</span>
        <button class="btn btn-green btn-sm" type="button" id="blBulkUnbanBtn" disabled onclick="blUnbanSelected()">解封</button>
      </div>
    </div>

    <div class="card">
      <h3>
        <span class="h-title">异常告警 <span class="tip" tabindex="0" data-tip="触发可疑 /v1 User-Agent 告警的成员。">?</span></span>
        <span class="muted tnum" id="secFlaggedCount">0 人</span>
      </h3>
      <div style="overflow-x:auto;"><table id="secFlaggedTable"></table></div>
    </div>

    <div class="card">
      <h3>
        <span class="h-title">客户端观测 <span class="tip" tabindex="0" data-tip="近期 /v1 UA，可一键加白或拉黑">?</span></span>
        <span class="muted tnum" id="secObservedCount">0 条</span>
      </h3>
      <div style="overflow-x:auto;"><table id="secObservedTable"></table></div>
    </div>

    <div class="card">
      <h3>
        <span class="h-title">过滤策略 <span class="tip" tabindex="0" data-tip="子串或 re: 正则，<empty> 为空 UA">?</span></span>
        <div class="row-flex">
          <span class="badge b-primary" id="secModeBadge">--</span>
          <button class="btn btn-primary btn-sm" type="button" onclick="saveSecurityPolicy()">保存策略</button>
        </div>
      </h3>
      <div style="margin-bottom:12px; max-width:340px;">
        <label class="fld">拦截模式</label>
        <select id="sec_mode">
          <option value="off">off — 关闭检测</option>
          <option value="audit">audit — 仅标记告警（推荐初期观察）</option>
          <option value="denylist">denylist — 拦截黑名单 UA</option>
          <option value="allowlist">allowlist — 仅放行白名单 UA</option>
        </select>
      </div>
      <div class="grid-2">
        <div>
          <label class="fld">黑名单规则（每行一条）</label>
          <textarea id="sec_denylist" rows="5" class="mono" placeholder="Go-http-client&#10;One-API&#10;New-API&#10;<empty>"></textarea>
        </div>
        <div>
          <label class="fld">白名单规则（每行一条）</label>
          <textarea id="sec_allowlist" rows="5" class="mono" placeholder="SillyTavern&#10;undici&#10;node-fetch&#10;Mozilla/5.0"></textarea>
        </div>
      </div>
    </div>
  </section>

  <!-- ==================== 4. 站点设置 ==================== -->
  <section id="tab-settings" class="panel">
    <div class="page-head">
      <button class="btn btn-primary" onclick="saveSettings()">保存全部设置</button>
    </div>

    <div class="card maint-card" id="maintSettingCard">
      <div class="maint-head">
        <div class="maint-head-left">
          <span class="h-title">技术性闭站 <span class="tip" tabindex="0" data-tip="闭站暂停社区调用，免未用饭票审计">?</span></span>
          <span class="badge b-ok" id="maintStatusBadge">正常营业</span>
        </div>
        <div class="maint-head-right">
          <input type="hidden" id="set_site_maintenance_closed" value="0" />
          <button type="button" role="switch" class="g-switch" id="set_site_maintenance_closed_sw" aria-checked="false" aria-label="切换技术性闭站" onclick="toggleMaintClosedSwitch()"></button>
        </div>
      </div>
      <div class="maint-sub">开启后暂停社区 Discord 登录、摇号与社区 Key 调用；管理员后台与手动自用 Key 不受影响，闭站期间未用中签额度自动豁免违规审计。</div>
      <div>
        <label class="fld" for="set_site_maintenance_message">闭站维护公告</label>
        <textarea id="set_site_maintenance_message" rows="2" placeholder="雲妈小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！"></textarea>
      </div>
    </div>

    <div class="card">
      <div class="grid-2">
        <div>
          <label class="fld">站点名称</label>
          <input id="set_site_title" />
        </div>
        <div>
          <label class="fld">公网域名 Base URL <span class="tip" tabindex="0" data-tip="填固定域名，留空沿用当前地址">?</span></label>
          <input id="set_public_base_url" placeholder="https://yunma.yourdomain.me" />
        </div>
        <div>
          <label class="fld">Discord Client ID <span class="tip" tabindex="0" data-tip="Discord OAuth2 应用 ID">?</span></label>
          <input id="set_discord_client_id" />
        </div>
        <div>
          <label class="fld">Discord Client Secret <span class="tip" tabindex="0" data-tip="不回显明文，留空保持原 Secret">?</span></label>
          <input id="set_discord_client_secret" type="password" placeholder="留空不修改" />
        </div>
        <div>
          <label class="fld">目标服务器 Guild ID <span class="tip" tabindex="0" data-tip="多个服务器 ID 用英文逗号分隔">?</span></label>
          <input id="set_discord_allowed_guild_ids" />
        </div>
        <div>
          <label class="fld">目标服务器展示名称</label>
          <input id="set_discord_guild_name" />
        </div>
        <div>
          <label class="fld">Discord Redirect URI <span class="tip" tabindex="0" data-tip="留空自动拼当前域名回调地址">?</span></label>
          <input id="set_discord_redirect_uri" />
        </div>
        <div>
          <label class="fld">Discord 核验模式 <span class="tip" tabindex="0" data-tip="默认纯 OAuth2 核验，无需 Bot">?</span></label>
          <select id="set_discord_auth_mode">
            <option value="oauth_guild">纯 OAuth2 服务器成员核验（推荐）</option>
            <option value="bot_role">Bot 身份组分档（预留）</option>
          </select>
        </div>
        <div>
          <label class="fld">全局隐私正文开关 <span class="tip" tabindex="0" data-tip="建议保持 0，仅排障时临时开启">?</span></label>
          <select id="set_global_save_payload">
            <option value="0">0 — 严格隐私隔离（推荐）</option>
            <option value="1">1 — 允许按 Key 单独留存</option>
          </select>
        </div>
      </div>
      <div style="margin-top:14px;">
        <label class="fld">门户顶部公告</label>
        <textarea id="set_site_announcement" rows="2"></textarea>
      </div>
      <div style="margin-top:14px;">
        <label class="fld">未登录大门副标题文案</label>
        <input id="set_gate_subtitle" placeholder="类脑社区专属公益酒馆反代 · 验证成员身份后即可开饭" />
      </div>
      <hr class="g-div" />
      <h3 style="margin-top:4px;">
        <span class="h-title">身份组与周期 <span class="tip" tabindex="0" data-tip="留空仅核验在群，命中禁入组即拒绝">?</span></span>
      </h3>
      <div class="grid-2">
        <div>
          <label class="fld">必选身份组 Role ID（逗号或换行分隔，满足其一放行）</label>
          <textarea id="set_discord_required_role_ids" rows="2" class="mono" placeholder="留空表示仅核验在群且过筛查"></textarea>
        </div>
        <div>
          <label class="fld">禁入身份组 Role ID（逗号或换行分隔，命中任意拒绝）</label>
          <textarea id="set_discord_blocked_role_ids" rows="2" class="mono" placeholder="例如违规/受限身份组 ID"></textarea>
        </div>
        <div>
          <label class="fld">饭票周期续期天数 <span class="tip" tabindex="0" data-tip="每 N 天续期一次，0 为无需续期">?</span></label>
          <input id="set_portal_activation_days" type="number" min="0" placeholder="7" />
        </div>
        <div>
          <label class="fld">后台静默复核间隔（小时） <span class="tip" tabindex="0" data-tip="定时静默复核身份，0 为仅登录时">?</span></label>
          <input id="set_discord_reverify_hours" type="number" min="0" placeholder="24" />
        </div>
      </div>
    </div>
  </section>

  <!-- ==================== 10. 管理员后台 ==================== -->
  <section id="tab-admin-security" class="panel">
    <div class="page-head">
      <button class="btn btn-ghost btn-sm" type="button" onclick="loadAdminAuthConfig()">刷新</button>
    </div>

    <div class="card peer-card" id="adminAuthSecurityCard">
      <h3>
        <span class="h-title"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/></svg>管理员 2FA 与设备安全</span>
        <span class="aas-head-badges" id="aasBadges"><span class="badge b-dim">读取中...</span></span>
      </h3>
      <div class="aas-note hidden" id="aasFallbackNote" style="margin-bottom:10px;">认证配置接口暂未就绪，以下为默认状态；后端上线后刷新本页即可读取真实配置。</div>
      <div class="aas-grid">
        <div class="aas-sec">
          <h4><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>修改密码</h4>
          <input id="aasCurPw" type="password" placeholder="当前密码" autocomplete="current-password" />
          <input id="aasNewPw" type="password" placeholder="新密码（至少 10 位）" autocomplete="new-password" />
          <input id="aasNewPw2" type="password" placeholder="再次输入新密码" autocomplete="new-password" />
          <div class="aas-note" id="aasPwNote">修改密码属于高危操作，提交时可能需要完成二次验证。</div>
          <div class="aas-row"><button class="btn btn-primary btn-sm" type="button" id="aasPwBtn" onclick="changeAdminPassword()">更新密码</button></div>
        </div>

        <div class="aas-sec">
          <h4><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M8.5 7.6a13 13 0 0 1 7 0M8.5 16.6c2.3.7 4.7.7 7 0"/><path d="M7.4 7.8 5 8.6C3.5 11.3 2.8 14 3 17c1.4 1.1 2.9 1.8 4.5 2.2l1-1.8M16.6 7.8l2.4.8c1.5 2.7 2.2 5.4 2 8.4-1.4 1.1-2.9 1.8-4.5 2.2l-1-1.8"/><circle cx="9.5" cy="13" r="1"/><circle cx="14.5" cy="13" r="1"/></svg>Discord 绑定 <span class="tip" tabindex="0" data-tip="绑定管理员本人 Discord，作为登录双通道主凭证。">?</span></h4>
          <div class="aas-note" id="aasDiscordStatus">未绑定</div>
          <div class="aas-row"><button class="btn btn-tonal btn-sm" type="button" onclick="startAdminDiscordBind()">OAuth 一键绑定</button></div>
          <div class="aas-row">
            <input id="aasDiscordId" class="mono" inputmode="numeric" placeholder="Discord ID" />
            <button class="btn btn-ghost btn-sm" type="button" onclick="saveAdminDiscord()">保存绑定</button>
            <button class="btn btn-red btn-sm" type="button" id="aasDiscordUnbindBtn" onclick="unbindAdminDiscord()">解绑</button>
          </div>
        </div>

        <div class="aas-sec">
          <h4><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>动态验证码 <span class="tip" tabindex="0" data-tip="支持 iOS 密码等 TOTP 应用">?</span> <span class="badge b-dim" id="aasTotpBadge">未启用</span></h4>
          <div class="aas-row">
            <button class="btn btn-tonal btn-sm" type="button" id="aasTotpSetupBtn" onclick="setupAdminTotp()">开启 / 重置 TOTP</button>
            <button class="btn btn-red btn-sm hidden" type="button" id="aasTotpDisableBtn" onclick="disableAdminTotp()">停用 TOTP</button>
          </div>
          <div class="aas-setup hidden" id="aasTotpSetup">
            <div class="aas-qr" id="aasTotpQr"></div>
            <div class="aas-setup-side">
              <div class="aas-note">用密码 App 扫码，或手动输入以下密钥：</div>
              <div class="aas-secret" id="aasTotpSecret"></div>
              <div class="aas-row">
                <button class="btn btn-ghost btn-sm" type="button" onclick="copyAdminTotpSecret()">复制密钥</button>
                <a class="btn btn-ghost btn-sm" id="aasTotpUri" href="#">在密码 App 中打开</a>
              </div>
              <input id="aasTotpCode" class="aas-code" type="text" inputmode="numeric" pattern="[0-9]*" autocomplete="one-time-code" maxlength="6" placeholder="000000" />
              <button class="btn btn-primary btn-sm" type="button" id="aasTotpEnableBtn" onclick="enableAdminTotp()">确认启用</button>
            </div>
          </div>
        </div>

        <div class="aas-sec">
          <h4><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6"/><path d="m15.5 7.5 3 3L22 7l-3-3"/></svg>通行密钥 <span class="tip" tabindex="0" data-tip="FaceID、指纹或 YubiKey 多设备">?</span></h4>
          <div class="aas-pk-list" id="aasPkList"><div class="aas-note">暂无已注册的 Passkey</div></div>
          <div class="aas-row">
            <input id="aasPkName" placeholder="设备名称" maxlength="40" />
            <button class="btn btn-primary btn-sm" type="button" id="aasPkAddBtn" onclick="registerAdminPasskey('platform', this)">本机指纹 / FaceID</button>
            <button class="btn btn-ghost btn-sm" type="button" id="aasPkAddXBtn" onclick="registerAdminPasskey('cross-platform', this)">硬件密钥 / 扫码</button>
          </div>
        </div>

        <div class="aas-sec">
          <h4><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="2" y="4" width="14" height="11" rx="2"/><rect x="15" y="9" width="7" height="12" rx="1.5"/><path d="M6 19h6"/></svg>信任设备</h4>
          <div class="aas-note">当前信任凭证版本：<b class="tnum" id="aasSessVer">--</b>。吊销后，所有勾选过「信任此设备 30 天」的手机和电脑都需要重新完成二步验证。</div>
          <div class="aas-row"><button class="btn btn-red btn-sm" type="button" onclick="revokeAdminSessions()">注销全部信任设备</button></div>
        </div>
      </div>
    </div>
  </section>
</main>

<!-- ==================== MODALS ==================== -->
<div class="modal-bg" id="modalBanReason" onclick="if(event.target===this)closeModal('modalBanReason')">
  <div class="modal ban-modal" role="dialog" aria-label="封禁成员">
    <h3><span>封禁成员</span><button class="btn btn-ghost btn-sm" type="button" onclick="closeModal('modalBanReason')" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button></h3>
    <div class="ban-target" id="banTargetText"></div>
    <div class="ban-pills" id="banReasonPills">
      <button type="button" class="ban-pill" data-reason="中转盗刷" onclick="banPickReason(this)">中转盗刷</button>
      <button type="button" class="ban-pill" data-reason="异常脚本" onclick="banPickReason(this)">异常脚本</button>
      <button type="button" class="ban-pill" data-reason="账号共享" onclick="banPickReason(this)">账号共享</button>
      <button type="button" class="ban-pill" data-reason="违反群规" onclick="banPickReason(this)">违反群规</button>
      <button type="button" class="ban-pill" data-reason="测试封禁" onclick="banPickReason(this)">测试封禁</button>
    </div>
    <input id="banReasonInput" maxlength="120" placeholder="自定义封禁理由（可选）" oninput="banSyncPills()" />
    <div class="row-flex" style="justify-content:flex-end;margin-top:14px;">
      <button class="btn btn-ghost" type="button" onclick="closeModal('modalBanReason')">取消</button>
      <button class="btn btn-red" type="button" id="banConfirmBtn" onclick="confirmBan()">确认封禁</button>
    </div>
  </div>
</div>

<div class="modal-bg" id="modalStepUp" onclick="if(event.target===this)cancelStepUp()">
  <div class="modal" role="dialog" aria-label="高危操作二次验证">
    <h3><span>高危操作二次验证</span><button class="btn btn-ghost btn-sm" type="button" style="width:auto;min-height:0;" onclick="cancelStepUp()" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button></h3>
    <div class="su-box">
      <div class="aas-note">该操作涉及管理员凭证或数据导出，请完成一次身份验证；验证有效期内无需重复验证。</div>
      <div class="su-box" id="stepUpTotpBox">
        <input id="stepUpCode" class="su-code" type="text" inputmode="numeric" pattern="[0-9]*" autocomplete="one-time-code" maxlength="6" placeholder="000000" aria-label="6 位 TOTP 验证码" />
        <button class="btn btn-primary" type="button" id="stepUpTotpBtn" onclick="submitStepUpTotp()">验证 6 位 TOTP 验证码</button>
      </div>
      <div class="su-or" id="stepUpOr">或</div>
      <button class="btn btn-tonal" type="button" id="stepUpPkBtn" onclick="stepUpPasskey()"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 11v3a8 8 0 0 1-1 4"/><path d="M8.5 7.5A5 5 0 0 1 17 11v1.5a12 12 0 0 1-.6 3.8"/><path d="M6 10a6.5 6.5 0 0 1 .7-2.9"/><path d="M6 13.5a14 14 0 0 1-.4 3.5"/><path d="M14 13.5c0 2.3-.4 4.4-1.2 6.3"/><path d="M4.5 4.9A9.5 9.5 0 0 1 21.5 11v1"/></svg>Passkey 刷脸 / 指纹验证</button>
      <div class="su-msg" id="stepUpMsg"></div>
    </div>
  </div>
</div>

<div class="modal-bg" id="modalLocalGuide" onclick="if(event.target===this)closeModal('modalLocalGuide')">
  <div class="modal">
    <h3><span>本地抓号说明（多号连抓）</span><button class="btn btn-ghost btn-sm" onclick="closeModal('modalLocalGuide')" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button></h3>
    <ol style="padding-left:18px; line-height:1.85; font-size:0.88rem;">
      <li>点击<b>「下载抓号器 (.bat)」</b>并<b>双击运行</b>（Windows 原生免装依赖）。</li>
      <li>自动唤起本机正版 Chrome / Edge 打开 <code>aistudio.google.com</code>，使用 <b>Passkey / YubiKey / Google 账号</b>登录。</li>
      <li>登完自动提取 <code>HttpOnly</code> Cookie、识别档位并加密同步回 VPS，<b>本地关机照常 24h 运行</b>。</li>
      <li><b>一次下载 2 小时内可连续抓取多个账号</b>：每抓完一个按回车即可继续登录下一个号，无需重复下载。</li>
    </ol>
    <div class="row-flex" style="justify-content:flex-end; margin-top:12px;">
      <a class="btn btn-primary btn-sm" href="/__zy/admin/accounts/local-login-bat" onclick="closeModal('modalLocalGuide');toast('已下载，双击运行即可')">立即下载 (.bat)</a>
    </div>
  </div>
</div>

<div class="modal-bg" id="modalImportAcc" onclick="if(event.target===this)closeModal('modalImportAcc')">
  <div class="modal">
    <h3><span>导入 Cookie</span><button class="btn btn-ghost btn-sm" onclick="closeModal('modalImportAcc')" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button></h3>
    <div class="imp-fmt-tips">
      <div><b>支持 3 种标准格式：</b></div>
      <div>1. 浏览器导出的 JSON Cookie 数组</div>
      <div>2. 键值对 JSON（如 <code>{"SAPISID":"...", ...}</code>）</div>
      <div>3. 原始 HTTP Cookie 请求头 / Netscape</div>
    </div>
    <div class="grid-2" style="gap:10px; margin-bottom:10px;">
      <div>
        <label class="fld">账号备注前缀</label>
        <input id="impAccPrefix" value="Google" placeholder="可选，如 Google" />
      </div>
      <div>
        <label class="fld">Google 账号序号</label>
        <input id="impAccAuthUser" placeholder="/u/ 后数字，留空自动探测" inputmode="numeric" />
      </div>
    </div>
    <div>
      <div class="row-flex" style="justify-content:space-between; align-items:center; margin-bottom:5px;">
        <label class="fld" style="margin:0;">Cookie 内容 <span class="tip" tabindex="0" data-tip="留空序号将自动探测全部子账号">?</span></label>
        <button class="btn btn-ghost btn-sm" type="button" onclick="pasteImpCookies()">从剪贴板粘贴</button>
      </div>
      <textarea id="impAccCookies" rows="6" class="mono" placeholder="粘贴 JSON 数组、键值 JSON、Cookie 头或 Netscape..."></textarea>
    </div>
    <div class="row-flex" style="justify-content:flex-end; margin-top:14px;">
      <button class="btn btn-ghost" onclick="closeModal('modalImportAcc')">取消</button>
      <button class="btn btn-primary" id="btnDoImportAcc" onclick="doImportAccounts()">开始探测并导入</button>
    </div>
  </div>
</div>

<div class="modal-bg" id="modalNewKey" onclick="if(event.target===this)closeModal('modalNewKey')">
  <div class="modal">
    <h3><span id="mkModalTitle">签发手工独立 Key</span><button class="btn btn-ghost btn-sm" onclick="closeModal('modalNewKey')" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button></h3>
    <input type="hidden" id="mkEditKeyId" value="" />
    <div class="modal-grid-2">
      <div style="grid-column: 1 / -1;"><label class="fld">备注名</label><input id="mkName" placeholder="如 亲友A" /></div>
      <div><label class="fld">每分钟限速 (RPM)</label><input id="mkRpm" type="number" value="10" /></div>
      <div><label class="fld">生命周期总次 (-1 不限)</label><input id="mkTotal" type="number" value="-1" /></div>
      <div id="mkExpWrap" style="grid-column: 1 / -1;">
        <label class="fld">有效期</label>
        <select id="mkExpHours">
          <option value="">永久有效</option><option value="24">1 天</option>
          <option value="168">7 天</option><option value="720">30 天</option>
        </select>
      </div>
    </div>
    <div class="muted" style="font-size:0.74rem; margin:10px 0 6px;">日额填 0 不占用摇号公池；填 -1 按实际调用扣减</div>
    <div class="modal-grid-2" id="mkBucketsGrid"></div>
    <div style="margin-top:10px;">
      <label class="fld">模型白名单（留空全部可用，逗号分隔）</label>
      <input id="mkModels" class="mono" placeholder="留空表示全部模型可用" />
    </div>
    <div class="row-flex" style="justify-content:flex-end; margin-top:14px;">
      <button class="btn btn-ghost" onclick="closeModal('modalNewKey')">取消</button>
      <button class="btn btn-primary" id="mkSubmitBtn" onclick="createManualKey()">创建并复制 Key</button>
    </div>
  </div>
</div>

<div class="modal-bg" id="modalEditUser" onclick="if(event.target===this)closeModal('modalEditUser')">
  <div class="modal">
    <h3><span id="editUserTitle">调整用户额度</span><button class="btn btn-ghost btn-sm" onclick="closeModal('modalEditUser')" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button></h3>
    <input type="hidden" id="euDiscordId" />
    <div class="modal-grid-2">
      <div><label class="fld">4-carbon 日额</label><input id="eu4C" type="number" value="25" /></div>
      <div><label class="fld">4-neon 日额</label><input id="eu4N" type="number" value="25" /></div>
      <div><label class="fld">helium 日额</label><input id="eu4He" type="number" value="50" /></div>
      <div><label class="fld">4-hydrogen 日额</label><input id="eu4H" type="number" value="50" /></div>
      <div><label class="fld">3.1-pro 日额</label><input id="euPro" type="number" value="25" /></div>
      <div><label class="fld">3.8-flash 日额</label><input id="euFlash" type="number" value="50" /></div>
      <div style="grid-column: 1 / -1;"><label class="fld">每分钟限速 (RPM)</label><input id="euRpm" type="number" value="10" /></div>
    </div>
    <div class="row-flex" style="justify-content:flex-end; margin-top:14px;">
      <button class="btn btn-ghost" onclick="closeModal('modalEditUser')">取消</button>
      <button class="btn btn-primary" onclick="saveUserQuota()">保存覆写</button>
    </div>
  </div>
</div>

<div class="modal-bg" id="modalBucket" onclick="if(event.target===this)closeModal('modalBucket')">
  <div class="modal">
    <h3><span>编辑标准 pg-* 模型池参数</span><button class="btn btn-ghost btn-sm" onclick="closeModal('modalBucket')" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button></h3>
    <div class="modal-grid-2">
      <div style="grid-column: 1 / -1;"><label class="fld">标准模型 ID（如 pg-gemini-3.7-flash）</label><input id="bkId" class="mono" placeholder="pg-gemini-3.7-flash" /></div>
      <div style="grid-column: 1 / -1;"><label class="fld">展示名称</label><input id="bkName" placeholder="pg-gemini-3.7-flash" /></div>
      <div><label class="fld">最低起申 (min_claim)</label><input id="bkMinClaim" type="number" min="1" value="10" /></div>
      <div><label class="fld">最高申请 (max_claim)</label><input id="bkMaxClaim" type="number" min="1" value="30" /></div>
      <div><label class="fld">总池覆写 (-1=自动100%)</label><input id="bkPoolOverride" type="number" min="-1" value="-1" /></div>
      <div><label class="fld">默认日额 (0关/-1不限)</label><input id="bkLimit" type="number" value="25" /></div>
      <div style="grid-column: 1 / -1;"><label class="fld">匹配关键词（逗号分隔，如 gemini-3.7-flash）</label><input id="bkPatterns" class="mono" placeholder="gemini-3.7-flash" /></div>
    </div>
    <div class="row-flex" style="justify-content:flex-end; margin-top:14px;">
      <button class="btn btn-ghost" onclick="closeModal('modalBucket')">取消</button>
      <button class="btn btn-primary" onclick="saveBucket()">保存</button>
    </div>
  </div>
</div>

<div class="modal-bg" id="modalGrantDirect" onclick="if(event.target===this)closeModal('modalGrantDirect')">
  <div class="modal">
    <h3><span>手动直发单模型饭票</span><button class="btn btn-ghost btn-sm" onclick="closeModal('modalGrantDirect')" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button></h3>
    <div class="grid-2" style="gap:10px;">
      <div><label class="fld">目标 Discord ID</label><input id="gdDiscordId" class="mono" placeholder="123456789012345678" /></div>
      <div><label class="fld">模型池</label><select id="gdBucketId"></select></div>
      <div style="grid-column: 1 / -1;"><label class="fld">直发额度（次）</label><input id="gdQuota" type="number" min="1" value="20" /></div>
    </div>
    <div class="row-flex" style="justify-content:flex-end; margin-top:14px;">
      <button class="btn btn-ghost" onclick="closeModal('modalGrantDirect')">取消</button>
      <button class="btn btn-primary" onclick="submitGrantDirect()">确认直发</button>
    </div>
  </div>
</div>

<div class="modal-bg" id="modalUpstream" onclick="if(event.target===this)closeModal('modalUpstream')">
  <div class="modal" style="max-width:650px; max-height:90vh; overflow:auto;">
    <h3>
      <span id="upModalTitle">新增独立上游</span>
      <div class="row-flex">
        <button class="btn btn-tonal btn-sm" type="button" onclick="applyClaudeOAuthPreset()"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M13 2 4 14h7l-1 8 9-12h-7z"/></svg>一键填入 Claude Code OAuth 防封保护预设</button>
        <button class="btn btn-ghost btn-sm" onclick="closeModal('modalUpstream')" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button>
      </div>
    </h3>
    <input type="hidden" id="upId" />
    <div class="grid-2" style="gap:10px;">
      <div><label class="fld">上游名称</label><input id="upName" placeholder="如 Claude Code OAuth" /></div>
      <div><label class="fld">模型路由前缀 <span class="tip" tabindex="0" data-tip="如 claude-，该前缀模型走此上游">?</span></label><input id="upPrefix" class="mono" placeholder="如 claude-" /></div>
      <div style="grid-column: 1 / -1;"><label class="fld">接口 Base URL（OpenAI 兼容地址）</label><input id="upBaseUrl" class="mono" placeholder="https://api.example.com/v1" /></div>
      <div><label class="fld">API Key / OAuth Token</label><input id="upApiKey" type="password" class="mono" placeholder="sk-... 或 OAuth Token" /></div>
      <div><label class="fld">最大并发数 (max_concurrency)</label><input id="upMaxConc" type="number" min="1" value="1" /></div>
      <div><label class="fld">最小请求冷却间隔秒数 (min_interval_sec)</label><input id="upMinInterval" type="number" min="0" step="0.5" value="0" placeholder="如 15" /></div>
      <div>
        <label class="fld">访问权限范围 (access_scope)</label>
        <select id="upAccessScope" onchange="syncUpstreamFormFields()">
          <option value="public">public — 全站公开</option>
          <option value="whitelist">whitelist — 指定 Discord 白名单</option>
          <option value="admin_only">admin_only — 仅管理员 / 手动 Key 自用</option>
        </select>
      </div>
      <div id="upWhitelistWrap" class="hidden" style="grid-column: 1 / -1;">
        <label class="fld">放行 Discord ID 白名单（逗号或换行分隔）</label>
        <input id="upWhitelistIds" class="mono" placeholder="123456789012345678, 987654321098765432" />
      </div>
      <div>
        <label class="fld">出站代理模式 (outbound_mode)</label>
        <select id="upOutboundMode" onchange="syncUpstreamFormFields()">
          <option value="direct">direct — VPS 直连</option>
          <option value="flclash">flclash — 走内置 FlClash 并锁定策略组</option>
          <option value="custom_proxy">custom_proxy — 自定义固定代理 URL</option>
        </select>
      </div>
      <div id="upFlclashGrpWrap" class="hidden">
        <label class="fld">锁定 FlClash 策略组 <span class="tip" tabindex="0" data-tip="自动写入分流规则，锁定纯净节点">?</span></label>
        <input id="upFlclashGroup" list="fcGroupsDatalist" placeholder="选择或输入纯净节点策略组名" />
        <datalist id="fcGroupsDatalist"></datalist>
      </div>
      <div id="upCustomProxyWrap" class="hidden">
        <label class="fld">自定义代理 URL</label>
        <input id="upCustomProxyUrl" class="mono" placeholder="http://127.0.0.1:7890 或 socks5://..." />
      </div>
      <div style="grid-column: 1 / -1;">
        <label class="fld">防封与运维备注 (protection_note)</label>
        <input id="upProtectionNote" placeholder="如 单并发 + 15s 间隔冷却 + 固定纯净节点防跳 IP" />
      </div>
    </div>
    <div class="row-flex" style="justify-content:flex-end; margin-top:14px;">
      <button class="btn btn-ghost" onclick="closeModal('modalUpstream')">取消</button>
      <button class="btn btn-primary" onclick="saveUpstream()">保存上游</button>
    </div>
  </div>
</div>

<!-- FlClash Modals -->
<div class="modal-bg" id="modalFcUrlProfile" onclick="if(event.target===this)closeModal('modalFcUrlProfile')">
  <div class="modal">
    <h3><span>新增远程订阅配置</span><button class="btn btn-ghost btn-sm" onclick="closeModal('modalFcUrlProfile')" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button></h3>
    <div class="grid-2" style="gap:10px;">
      <div><label class="fld">配置名称（选填）</label><input id="fcUrlProfName" placeholder="如 机场主订阅" /></div>
      <div><label class="fld">自动更新间隔（分钟，0=关闭）</label><input id="fcUrlProfAutoMin" type="number" min="0" value="720" /></div>
      <div style="grid-column: 1 / -1;"><label class="fld">FlClash / Clash Meta 订阅链接</label><input id="fcUrlProfUrl" class="mono" placeholder="https://..." /></div>
    </div>
    <div class="row-flex" style="justify-content:flex-end; margin-top:14px;">
      <button class="btn btn-ghost" onclick="closeModal('modalFcUrlProfile')">取消</button>
      <button class="btn btn-primary" onclick="saveFcUrlProfile()">拉取并激活</button>
    </div>
  </div>
</div>

<div class="modal-bg" id="modalFcYamlProfile" onclick="if(event.target===this)closeModal('modalFcYamlProfile')">
  <div class="modal" style="max-width:720px;">
    <h3><span id="fcYamlModalTitle">导入 / 编辑本地 YAML 配置</span><button class="btn btn-ghost btn-sm" onclick="closeModal('modalFcYamlProfile')" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button></h3>
    <input type="hidden" id="fcYamlProfId" />
    <div style="margin-bottom:10px;">
      <label class="fld">配置名称</label>
      <input id="fcYamlProfName" placeholder="FlClash 本地配置" />
    </div>
    <textarea id="fcYamlProfContent" rows="13" class="mono" placeholder="proxies:&#10;  - name: ..."></textarea>
    <div class="row-flex" style="justify-content:flex-end; margin-top:14px;">
      <button class="btn btn-ghost" onclick="closeModal('modalFcYamlProfile')">取消</button>
      <button class="btn btn-primary" onclick="saveFcYamlProfile()">保存并热重载</button>
    </div>
  </div>
</div>

<div class="modal-bg" id="modalFcProfileMeta" onclick="if(event.target===this)closeModal('modalFcProfileMeta')">
  <div class="modal">
    <h3><span>编辑配置设置</span><button class="btn btn-ghost btn-sm" onclick="closeModal('modalFcProfileMeta')" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button></h3>
    <input type="hidden" id="fcMetaProfId" />
    <div class="grid-2" style="gap:10px;">
      <div><label class="fld">配置名称</label><input id="fcMetaProfName" /></div>
      <div><label class="fld">自动更新间隔（分钟，0=关闭）</label><input id="fcMetaProfAutoMin" type="number" min="0" value="720" /></div>
      <div style="grid-column: 1 / -1;"><label class="fld">更新订阅 URL（留空保持原 URL 不变）</label><input id="fcMetaProfUrl" class="mono" placeholder="https://..." /></div>
    </div>
    <div class="row-flex" style="justify-content:flex-end; margin-top:14px;">
      <button class="btn btn-ghost" onclick="closeModal('modalFcProfileMeta')">取消</button>
      <button class="btn btn-primary" onclick="saveFcProfileMeta()">保存设置</button>
    </div>
  </div>
</div>

<div class="modal-bg" id="modalFcOverrideRules" onclick="if(event.target===this)closeModal('modalFcOverrideRules')">
  <div class="modal" style="max-width:680px;">
    <h3>
      <span>前置分流覆写规则 (Override Rules)</span>
      <div class="row-flex">
        <button class="btn btn-tonal btn-sm" type="button" onclick="insertAnthropicOverrideRule()">+ 插入 Claude 分流示例</button>
        <button class="btn btn-ghost btn-sm" onclick="closeModal('modalFcOverrideRules')" aria-label="关闭"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button>
      </div>
    </h3>
    <div class="muted" style="margin-bottom:8px;font-size:0.8rem;">每行一条标准 Clash 规则（置顶插入原订阅 rules 之前，优先级最高）。</div>
    <textarea id="fcOverrideRulesInput" rows="10" class="mono" placeholder="DOMAIN-SUFFIX,anthropic.com,静态家宽组"></textarea>
    <div class="row-flex" style="justify-content:flex-end; margin-top:14px;">
      <button class="btn btn-ghost" onclick="closeModal('modalFcOverrideRules')">取消</button>
      <button class="btn btn-primary" onclick="saveFcOverrideRules()">保存并热重载</button>
    </div>
  </div>
</div>

<div class="toast" id="toast"></div>
<div id="zyTipBox" role="tooltip"></div>

<script>
__THEME_WIDGET_JS__

let CSRF = '';
function readCsrfCookie() {
  try {
    const m = document.cookie.match(/(?:^|;\s*)gw_csrf=([^;]*)/);
    if (m) {
      const v = decodeURIComponent(m[1] || '');
      if (v) { CSRF = v; return v; }
    }
  } catch (e) {}
  return '';
}
function isCsrfFailure(status, data) {
  if (status !== 403) return false;
  const t = typeof data === 'string' ? data : JSON.stringify(data || {});
  return /csrf/i.test(t);
}
function isStepUpRequired(status, data) {
  if (status === 428) return true;
  if (status !== 403 || !data || typeof data !== 'object') return false;
  return data.error === 'stepup_required' || data.detail === 'stepup_required' || data.code === 'stepup_required';
}
async function api(url, opts = {}, _stepUpRetried = false, _csrfRetried = false) {
  opts.headers = Object.assign({}, opts.headers || {});
  const tok = readCsrfCookie() || CSRF;
  if (tok) opts.headers['X-CSRF-Token'] = tok;
  const r = await fetch(url, opts);
  const ct = r.headers.get('content-type') || '';
  const data = ct.includes('application/json') ? await r.json() : await r.text();
  if (!_csrfRetried && isCsrfFailure(r.status, data)) {
    await initCsrf();
    return api(url, opts, _stepUpRetried, true);
  }
  if (!_stepUpRetried && isStepUpRequired(r.status, data)) {
    const ok = await ensureStepUp(data && data.methods, true);
    if (ok) return api(url, opts, true, _csrfRetried);
    throw new Error('已取消高危操作二次验证');
  }
  if (!r.ok) throw new Error((data && (data.detail || data.message || (data.error && data.error.message) || data.error)) || `HTTP ${r.status}`);
  return data;
}
function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg; el.classList.add('show');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.remove('show'), 2500);
}
function syncModalScrollLock() {
  document.documentElement.classList.toggle('modal-open', !!document.querySelector('.modal-bg.open'));
}
function openModal(id) {
  const bg = document.getElementById(id);
  if (!bg) return;
  bg.classList.add('open');
  bg.scrollTop = 0;
  const box = bg.querySelector('.modal');
  if (box) box.scrollTop = 0;
  syncModalScrollLock();
}
function closeModal(id) {
  const bg = document.getElementById(id);
  if (bg) bg.classList.remove('open');
  syncModalScrollLock();
}
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    const open = Array.from(document.querySelectorAll('.modal-bg.open'));
    const top = open[open.length - 1];
    if (top) {
      if (top.id === 'modalStepUp') cancelStepUp();
      else { top.classList.remove('open'); syncModalScrollLock(); }
    }
  }
});
function fmtTok(n) {
  n = Number(n || 0);
  if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M';
  if (n >= 1e3) return (n / 1e3).toFixed(0) + 'K';
  return String(n);
}
function fmtBytes(b) {
  const n = Number(b || 0);
  if (!isFinite(n) || n <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let idx = 0, val = n;
  while (val >= 1024 && idx < units.length - 1) { val /= 1024; idx++; }
  return (val >= 100 || idx === 0 ? val.toFixed(0) : val.toFixed(2)) + ' ' + units[idx];
}
function fmtSpeed(bps) {
  return fmtBytes(bps) + '/s';
}
function fmtExpire(ts) {
  const n = Number(ts || 0);
  if (!n) return '';
  return fmtBjtDate(n);
}
function shortBucketTitle(name, fallbackId) {
  const raw = String(name || fallbackId || '').trim();
  return raw.replace(/\s*[\(（][^\)）]*[\)）]\s*$/g, '').trim() || raw;
}
function escAttr(s) {
  return String(s ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}
window._BUCKETS = [];
window._UPSTREAMS = [];
window._FL_STATE = {
  data: null,
  subTab: 'dashboard',
  proxyViewMode: 'list',
  expandedGroups: new Set(),
  activeGroup: '',
  hideTimeout: false,
  connPaused: false,
  logLevel: 'all',
  probeData: null,
  maskIp: true,
  proxySort: 'default',
  pollTimer: null,
};

function stopFlPoll() {
  if (window._FL_STATE.pollTimer) {
    clearInterval(window._FL_STATE.pollTimer);
    window._FL_STATE.pollTimer = null;
  }
}
let MON_POLL = null;
function stopMonitorPoll() {
  if (MON_POLL) { clearInterval(MON_POLL); MON_POLL = null; }
}
function startMonitorPoll() {
  stopMonitorPoll();
  MON_POLL = setInterval(() => {
    const p = document.getElementById('tab-monitor');
    if (!p || !p.classList.contains('active')) { stopMonitorPoll(); return; }
    if (document.hidden) return;
    loadMonitorTab(true);
  }, 5000);
}
document.addEventListener('visibilitychange', () => {
  const p = document.getElementById('tab-monitor');
  if (document.hidden || !p || !p.classList.contains('active')) return;
  loadMonitorTab(true);
  if (!MON_POLL) startMonitorPoll();
});
function startFlPoll() {
  stopFlPoll();
  window._FL_STATE.pollTimer = setInterval(() => {
    const p = document.getElementById('tab-mihomo');
    if (!p || !p.classList.contains('active')) { stopFlPoll(); return; }
    if (document.hidden) return;
    const st = window._FL_STATE.subTab;
    if (st === 'dashboard') loadMihomoTab(true);
    else if (st === 'connections' && !window._FL_STATE.connPaused) loadFcConnections(true);
    else if (st === 'logs') loadFcLogs(true);
  }, 2500);
}

const ADM_TABS = ['accounts', 'keys', 'quotas', 'settings', 'mihomo', 'monitor', 'logs', 'audit', 'blacklist', 'admin-security'];
const ADM_LEGACY_TABS = { models: 'quotas', security: 'audit', ops: 'monitor' };
function showTab(name, btn) {
  name = ADM_LEGACY_TABS[name] || name;
  if (!ADM_TABS.includes(name) || !document.getElementById('tab-' + name)) name = 'accounts';
  stopFlPoll();
  stopMonitorPoll();
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.nav-btn').forEach(b => b.classList.remove('active'));
  document.getElementById('tab-' + name).classList.add('active');
  const navBtn = btn || document.getElementById('nav-' + name);
  if (navBtn) navBtn.classList.add('active');
  if (name === 'accounts') loadAccountsTab();
  if (name === 'keys') loadKeysTab();
  if (name === 'quotas') loadModelsTab();
  if (name === 'settings') loadSettingsTab();
  if (name === 'mihomo') { loadMihomoTab(false); startFlPoll(); }
  if (name === 'monitor') { loadMonitorTab(); loadCompLog(); startMonitorPoll(); }
  if (name === 'logs') loadLogsTab();
  if (name === 'audit' || name === 'blacklist') loadSecurityTab();
  if (name === 'admin-security') loadAdminAuthConfig();
  syncAdmMobNav(name);
}
function setAuditView(view) {
  const penalty = view === 'penalty';
  const a = document.getElementById('auditSegAppeals');
  const b = document.getElementById('auditSegPenalty');
  if (a) { a.classList.toggle('active', !penalty); a.setAttribute('aria-selected', penalty ? 'false' : 'true'); }
  if (b) { b.classList.toggle('active', penalty); b.setAttribute('aria-selected', penalty ? 'true' : 'false'); }
  const va = document.getElementById('auditAppealsView');
  const vb = document.getElementById('auditPenaltyView');
  if (va) va.classList.toggle('hidden', penalty);
  if (vb) vb.classList.toggle('hidden', !penalty);
  if (penalty) loadSecurityTab(); else loadAppealsList();
}

/* ---------- Mobile portrait shell ---------- */
const ADM_TAB_TITLES = {
  accounts: '账号蓄池', keys: '用户密钥', quotas: '模型配额', settings: '站点设置', mihomo: 'FLClash',
  monitor: 'VPS监控', logs: '调用日志', audit: '用户审计', blacklist: '风险黑名单', 'admin-security': '管理员后台',
};
const ADM_GROUPS = [
  { id: 'core', label: '核心', tabs: ['accounts', 'keys', 'quotas'] },
  { id: 'net', label: '网络', tabs: ['mihomo', 'monitor'] },
  { id: 'risk', label: '风控', tabs: ['logs', 'audit', 'blacklist'] },
  { id: 'sys', label: '系统', tabs: ['settings', 'admin-security'] },
];
const admLastTabInGroup = new Map();
const ADM_DOCK = { mode: 'tabs', group: 'core', tab: 'accounts', shownGroup: '', shownMode: '', anim: 0, quiet: false };
function admReducedMotion() {
  try { return window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches; } catch (e) { return false; }
}
function admGroupOf(tab) { return (ADM_GROUPS.find(g => g.tabs.includes(tab)) || ADM_GROUPS[0]).id; }
function admNavIcon(tab) {
  const svg = document.querySelector('#nav-' + tab + ' svg');
  return svg ? svg.innerHTML : '<circle cx="12" cy="12" r="8"/>';
}
function admDockItemsHtml() {
  if (ADM_DOCK.mode === 'groups') {
    const curGroup = admGroupOf(ADM_DOCK.tab);
    return ADM_GROUPS.map((g, i) =>
      `<button type="button" class="adm-dock-item group${g.id === curGroup ? ' active' : ''}" style="--i:${i}" aria-label="${g.label}分组" onclick="admDockPickGroup('${g.id}', event)">${g.label}</button>`
    ).join('');
  }
  const g = ADM_GROUPS.find(x => x.id === ADM_DOCK.group) || ADM_GROUPS[0];
  return g.tabs.map((t, i) =>
    `<button type="button" class="adm-dock-item${t === ADM_DOCK.tab ? ' active' : ''}" style="--i:${i}" data-mtab="${t}" aria-current="${t === ADM_DOCK.tab ? 'page' : 'false'}" onclick="admMobGo('${t}')"><svg viewBox="0 0 24 24" aria-hidden="true">${admNavIcon(t)}</svg><span>${ADM_TAB_TITLES[t] || t}</span></button>`
  ).join('');
}
function admDockRender(animate) {
  const slots = document.getElementById('admDockSlots');
  const dock = document.getElementById('admMobDock');
  const toggle = document.getElementById('admDockToggle');
  if (!slots) return;
  const groupsMode = ADM_DOCK.mode === 'groups';
  if (dock) dock.classList.toggle('is-groups', groupsMode);
  if (toggle) toggle.setAttribute('aria-expanded', groupsMode ? 'true' : 'false');
  const token = ++ADM_DOCK.anim;
  const html = admDockItemsHtml();
  ADM_DOCK.shownMode = ADM_DOCK.mode;
  ADM_DOCK.shownGroup = ADM_DOCK.group;
  if (!animate || admReducedMotion() || !slots.children.length) {
    slots.classList.remove('entering-groups', 'entering-tabs');
    slots.innerHTML = html;
    return;
  }
  const olds = [...slots.children];
  olds.forEach((el, i) => { el.style.setProperty('--i', i); el.classList.add('leaving'); });
  const exitMs = 150 + Math.max(0, olds.length - 1) * 30;
  setTimeout(() => {
    if (token !== ADM_DOCK.anim) return;
    slots.classList.remove('entering-groups', 'entering-tabs');
    slots.innerHTML = html;
    void slots.offsetWidth;
    slots.classList.add(groupsMode ? 'entering-groups' : 'entering-tabs');
  }, exitMs);
}
function admDockRipple(ev) {
  if (admReducedMotion()) return;
  const dock = document.getElementById('admMobDock');
  if (!dock) return;
  const r = dock.getBoundingClientRect();
  let x = r.width / 2, y = r.height / 2;
  if (ev && (ev.clientX || ev.clientY)) { x = ev.clientX - r.left; y = ev.clientY - r.top; }
  else if (ev && ev.currentTarget && ev.currentTarget.getBoundingClientRect) {
    const b = ev.currentTarget.getBoundingClientRect();
    x = b.left + b.width / 2 - r.left; y = b.top + b.height / 2 - r.top;
  }
  const size = Math.max(r.width, r.height) * 2.4;
  const sp = document.createElement('span');
  sp.className = 'dock-ripple';
  sp.style.cssText = `left:${x}px;top:${y}px;width:${size}px;height:${size}px;`;
  dock.appendChild(sp);
  const done = () => { if (sp.parentNode) sp.remove(); };
  sp.addEventListener('animationend', done);
  setTimeout(done, 1000);
}
function admDockToggle(ev) {
  admDockRipple(ev);
  if (ADM_DOCK.mode === 'tabs') {
    ADM_DOCK.mode = 'groups';
  } else {
    ADM_DOCK.mode = 'tabs';
    ADM_DOCK.group = admGroupOf(ADM_DOCK.tab);
  }
  admDockRender(true);
}
function admDockPickGroup(gid, ev) {
  const g = ADM_GROUPS.find(x => x.id === gid);
  if (!g) return;
  admDockRipple(ev);
  ADM_DOCK.mode = 'tabs';
  ADM_DOCK.group = gid;
  if (admGroupOf(ADM_DOCK.tab) !== gid) {
    const target = admLastTabInGroup.get(gid) || g.tabs[0];
    ADM_DOCK.quiet = true;
    try { showTab(target, document.getElementById('nav-' + target)); } finally { ADM_DOCK.quiet = false; }
    try { window.scrollTo({ top: 0, behavior: 'smooth' }); } catch (e) { window.scrollTo(0, 0); }
  }
  admDockRender(true);
}
function syncAdmMobNav(name) {
  const t = document.getElementById('admMobTitle');
  if (t) t.textContent = ADM_TAB_TITLES[name] || '管理控制台';
  const gid = admGroupOf(name);
  ADM_DOCK.tab = name;
  admLastTabInGroup.set(gid, name);
  if (ADM_DOCK.quiet) return;
  if (ADM_DOCK.mode === 'tabs') {
    ADM_DOCK.group = gid;
    if (ADM_DOCK.shownMode === 'tabs' && ADM_DOCK.shownGroup === gid) {
      document.querySelectorAll('#admDockSlots [data-mtab]').forEach(b => {
        const on = b.dataset.mtab === name;
        b.classList.toggle('active', on);
        b.setAttribute('aria-current', on ? 'page' : 'false');
      });
    } else {
      admDockRender(false);
    }
  } else {
    document.querySelectorAll('#admDockSlots .adm-dock-item.group').forEach((b, i) => b.classList.toggle('active', ADM_GROUPS[i] && ADM_GROUPS[i].id === gid));
  }
}
function admMobGo(name) {
  showTab(name, document.getElementById('nav-' + name));
  try { window.scrollTo({ top: 0, behavior: 'smooth' }); } catch (e) { window.scrollTo(0, 0); }
}
function toggleAdmAppear(force) {
  const pop = document.getElementById('admAppearPop');
  const btn = document.getElementById('admAppearBtn');
  if (!pop || !btn) return;
  const open = typeof force === 'boolean' ? force : pop.classList.contains('hidden');
  pop.classList.toggle('hidden', !open);
  btn.classList.toggle('active', open);
  btn.setAttribute('aria-expanded', open ? 'true' : 'false');
}
document.addEventListener('click', e => {
  const wrap = document.getElementById('admAppearWrap');
  if (wrap && e.target && !wrap.contains(e.target)) toggleAdmAppear(false);
});
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape') return;
  toggleAdmAppear(false);
  if (ADM_DOCK.mode === 'groups') { ADM_DOCK.mode = 'tabs'; ADM_DOCK.group = admGroupOf(ADM_DOCK.tab); admDockRender(true); }
});
admLastTabInGroup.set('core', 'accounts');
admDockRender(false);

/* ---------- Dual-active peer cluster ---------- */
function peerAgo(ts) {
  let t = Number(ts || 0);
  if (!t) return '从未同步';
  if (t > 1e12) t = t / 1000;
  const sec = Math.max(0, Math.round(Date.now() / 1000 - t));
  if (sec < 5) return '刚刚';
  if (sec < 60) return sec + ' 秒前';
  if (sec < 3600) return Math.floor(sec / 60) + ' 分钟前';
  if (sec < 86400) return Math.floor(sec / 3600) + ' 小时前';
  return Math.floor(sec / 86400) + ' 天前';
}
function peerRemoteLine(remote) {
  if (!remote) return '';
  if (typeof remote === 'string') return remote;
  if (typeof remote !== 'object') return String(remote);
  const parts = [];
  if (remote.node_id) parts.push('节点 ' + remote.node_id);
  if (remote.role) parts.push(/^(primary|main|master)$/i.test(String(remote.role)) ? '主节点' : '姊妹节点');
  const healthy = remote.ok ?? remote.healthy ?? remote.online;
  if (healthy !== undefined) parts.push(healthy ? '远端在线' : '远端异常');
  if (remote.version) parts.push('版本 ' + fmtCoreVer(remote.version));
  if (remote.uptime_seconds != null) parts.push('运行 ' + Math.floor(Number(remote.uptime_seconds) / 3600) + ' 小时');
  if (remote.error) parts.push('错误：' + remote.error);
  if (!parts.length) {
    Object.keys(remote).slice(0, 4).forEach(k => {
      const v = remote[k];
      if (v !== null && typeof v !== 'object') parts.push(k + ': ' + v);
    });
  }
  return parts.join(' · ');
}
function renderPeerCluster(ps, remote) {
  ps = ps || {};
  window._ADM_PS = ps;
  const body = document.getElementById('peerClusterBody');
  const badge = document.getElementById('peerHealthBadge');
  const dot = document.getElementById('admMobPeerDot');
  let health = '单机未启用', cls = 'b-dim', dotCls = '';
  if (ps.enabled) {
    if (ps.last_pull_error) { health = '同步异常'; cls = 'b-err'; dotCls = 'err'; }
    else if (ps.last_pull_ok_at) {
      let t = Number(ps.last_pull_ok_at); if (t > 1e12) t = t / 1000;
      const age = Date.now() / 1000 - t;
      if (age > 600) { health = '同步延迟'; cls = 'b-warn'; dotCls = 'warn'; }
      else { health = '主备同步健康'; cls = 'b-ok'; dotCls = 'ok'; }
    } else { health = '等待首次同步'; cls = 'b-warn'; dotCls = 'warn'; }
    if (ps.failover_active) { health = '容灾接管中'; cls = 'b-warn'; dotCls = 'warn'; }
  }
  if (badge) { badge.className = 'badge ' + cls; badge.textContent = health; }
  if (dot) { dot.className = 'adm-peer-dot' + (dotCls ? ' ' + dotCls : ''); dot.title = '主备集群：' + health; }
  if (!body) return;
  const roleTxt = /^(primary|main|master)$/i.test(String(ps.role || '')) ? '主节点' : (ps.role ? '姊妹节点' : '单机');
  const peerId = ps.last_peer_node_id || ps.peer_url || '--';
  const primaryNode = ps.primary_node || ps.node_id || '本机';
  const standbyNode = [ps.node_id, ps.last_peer_node_id].find(x => x && x !== primaryNode) || peerId;
  const remoteTxt = peerRemoteLine(remote || ps.peer_remote_status);
  body.innerHTML = `
    <div class="peer-grid">
      <div class="peer-metric"><span class="k">当前主站</span><span class="v" title="${escAttr(primaryNode)}">${escAttr(primaryNode)}${ps.tunnel_state ? ` <span class="muted" style="font-size:0.74rem;font-weight:600;">(${escAttr(ps.tunnel_state)})</span>` : ''}</span></div>
      <div class="peer-metric"><span class="k">热备副机</span><span class="v mono" title="${escAttr(standbyNode)}">${escAttr(standbyNode)}</span></div>
      <div class="peer-metric"><span class="k">同步次数</span><span class="v">${Number(ps.pull_count || 0).toLocaleString()} <span class="muted" style="font-size:0.74rem;font-weight:600;">次</span></span></div>
      <div class="peer-metric"><span class="k">最近同步</span><span class="v">${escAttr(ps.enabled ? peerAgo(ps.last_pull_ok_at) : '--')}</span></div>
    </div>
    ${ps.enabled && ps.last_pull_error ? `<div class="peer-line err">最近一次拉取失败：${escAttr(ps.last_pull_error)}</div>` : ''}
    ${remoteTxt ? `<div class="peer-line">远端状态：${escAttr(remoteTxt)}</div>` : ''}
    ${!ps.enabled ? '<div class="peer-line">当前为单机模式，配置姊妹节点地址后即可开启双活冗余与双向互拉。</div>' : ''}
  `;
}
setTimeout(() => {
  api('/__zy/admin/overview')
    .then(d => renderPeerCluster(d && d.peer_sync, d && d.peer_remote_status))
    .catch(() => {});
}, 1500);

/* ==================== Admin 2FA, Passkey & Step-up ==================== */
let STEPUP_UNTIL = 0;
let ADMIN_AUTH = null;
let _stepUpPending = null;

function zyB64uToBuf(str) {
  let s = String(str || '').replace(/-/g, '+').replace(/_/g, '/');
  while (s.length % 4) s += '=';
  const bin = atob(s);
  const u = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
  return u;
}
function zyBufToB64u(buf) {
  if (!buf) return null;
  const u = new Uint8Array(buf);
  let s = '';
  for (let i = 0; i < u.length; i++) s += String.fromCharCode(u[i]);
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
function zyPkOptions(o) {
  o = o || {};
  return o.publicKey || (o.options && (o.options.publicKey || o.options)) || o;
}
function zyAssertionJson(cred) {
  return {
    id: cred.id, rawId: zyBufToB64u(cred.rawId), type: cred.type,
    response: {
      authenticatorData: zyBufToB64u(cred.response.authenticatorData),
      clientDataJSON: zyBufToB64u(cred.response.clientDataJSON),
      signature: zyBufToB64u(cred.response.signature),
      userHandle: zyBufToB64u(cred.response.userHandle),
    },
  };
}
async function zyRawPost(url, body, _csrfRetried = false) {
  const headers = { 'Content-Type': 'application/json' };
  const tok = readCsrfCookie() || CSRF;
  if (tok) headers['X-CSRF-Token'] = tok;
  const r = await fetch(url, { method: 'POST', headers, credentials: 'same-origin', body: JSON.stringify(body || {}) });
  const j = await r.json().catch(() => ({}));
  if (!_csrfRetried && isCsrfFailure(r.status, j)) {
    await initCsrf();
    return zyRawPost(url, body, true);
  }
  if (!r.ok || j.success === false) throw new Error(j.message || j.detail || (j.error && (j.error.message || j.error)) || `HTTP ${r.status}`);
  return j;
}
function zyTs(ts) {
  let t = Number(ts || 0);
  if (!t) return '从未';
  if (t < 1e12) t *= 1000;
  const d = new Date(t);
  const p2 = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())} ${p2(d.getHours())}:${p2(d.getMinutes())}`;
}
function stepUpActive() { return STEPUP_UNTIL > Date.now() / 1000 + 5; }
function noteStepUpUntil(v) {
  let t = Number(v || 0);
  if (t > 1e12) t = t / 1000;
  if (t > STEPUP_UNTIL) STEPUP_UNTIL = t;
}

/* ---------- Step-up modal ---------- */
function setStepUpMsg(text, cls) {
  const el = document.getElementById('stepUpMsg');
  if (el) { el.textContent = text || ''; el.className = 'su-msg' + (cls ? ' ' + cls : ''); }
}
function ensureStepUp(methods, force) {
  if (!force && stepUpActive()) return Promise.resolve(true);
  if (_stepUpPending) return _stepUpPending.promise;
  const list = (Array.isArray(methods) && methods.length) ? methods : ['totp', 'passkey'];
  const hasTotp = list.includes('totp');
  const hasPk = list.includes('passkey') && Boolean(window.PublicKeyCredential);
  document.getElementById('stepUpTotpBox').classList.toggle('hidden', !hasTotp);
  document.getElementById('stepUpPkBtn').classList.toggle('hidden', !hasPk);
  document.getElementById('stepUpOr').classList.toggle('hidden', !(hasTotp && hasPk));
  document.getElementById('stepUpCode').value = '';
  setStepUpMsg(hasTotp || hasPk ? '' : '当前浏览器不支持可用的验证方式', hasTotp || hasPk ? '' : 'err');
  let resolveFn;
  const promise = new Promise(res => { resolveFn = res; });
  _stepUpPending = { promise, resolve: resolveFn };
  openModal('modalStepUp');
  if (hasTotp) setTimeout(() => { const c = document.getElementById('stepUpCode'); if (c) c.focus(); }, 80);
  return promise;
}
function finishStepUp(ok, validUntil) {
  if (ok) noteStepUpUntil(validUntil || (Date.now() / 1000 + 300));
  closeModal('modalStepUp');
  const p = _stepUpPending;
  _stepUpPending = null;
  if (p) p.resolve(Boolean(ok));
  if (ok && ADMIN_AUTH) renderAdminAuth(ADMIN_AUTH);
}
function cancelStepUp() { finishStepUp(false); }
let _stepUpTotpBusy = false;
async function submitStepUpTotp() {
  const code = String(document.getElementById('stepUpCode').value || '').replace(/[^0-9]/g, '');
  if (code.length !== 6) { setStepUpMsg('请输入 6 位验证码', 'err'); return; }
  if (_stepUpTotpBusy) return;
  _stepUpTotpBusy = true;
  const btn = document.getElementById('stepUpTotpBtn');
  btn.disabled = true;
  setStepUpMsg('验证中...');
  try {
    const j = await zyRawPost('/__zy/admin/auth/stepup/totp', { code });
    setStepUpMsg('验证通过', 'ok');
    finishStepUp(true, j.stepup_valid_until || j.valid_until);
  } catch (e) {
    setStepUpMsg(e.message || '验证码错误或已过期', 'err');
    document.getElementById('stepUpCode').value = '';
  } finally {
    _stepUpTotpBusy = false;
    btn.disabled = false;
  }
}
async function stepUpPasskey() {
  if (!window.PublicKeyCredential || !navigator.credentials) { setStepUpMsg('当前浏览器不支持 Passkey', 'err'); return; }
  const btn = document.getElementById('stepUpPkBtn');
  btn.disabled = true;
  setStepUpMsg('请在设备上完成刷脸 / 指纹验证...');
  try {
    const o = zyPkOptions(await zyRawPost('/__zy/admin/auth/stepup/passkey/options', {}));
    const publicKey = Object.assign({}, o, { challenge: zyB64uToBuf(o.challenge) });
    if (Array.isArray(o.allowCredentials)) publicKey.allowCredentials = o.allowCredentials.map(c => Object.assign({}, c, { id: zyB64uToBuf(c.id) }));
    const cred = await navigator.credentials.get({ publicKey });
    if (!cred) throw new Error('未获取到 Passkey 凭据');
    const j = await zyRawPost('/__zy/admin/auth/stepup/passkey/verify', { credential: zyAssertionJson(cred) });
    setStepUpMsg('验证通过', 'ok');
    finishStepUp(true, j.stepup_valid_until || j.valid_until);
  } catch (e) {
    setStepUpMsg(e && e.name === 'NotAllowedError' ? '已取消 Passkey 验证或操作超时' : (e.message || 'Passkey 验证失败'), 'err');
  } finally {
    btn.disabled = false;
  }
}
document.addEventListener('input', e => {
  if (!e.target) return;
  if (e.target.id === 'stepUpCode' || e.target.id === 'aasTotpCode') {
    const v = String(e.target.value || '').replace(/[^0-9]/g, '').slice(0, 6);
    if (v !== e.target.value) e.target.value = v;
    if (e.target.id === 'stepUpCode' && v.length === 6) submitStepUpTotp();
  }
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && _stepUpPending) cancelStepUp();
  if (e.key === 'Enter' && e.target && e.target.id === 'stepUpCode') { e.preventDefault(); submitStepUpTotp(); }
});

/* ---------- Admin auth config panel ---------- */
function guessDeviceName() {
  const ua = navigator.userAgent || '';
  if (/iPhone/.test(ua)) return 'iPhone';
  if (/iPad/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) return 'iPad';
  if (/Android/.test(ua)) return 'Android';
  if (/Macintosh|Mac OS X/.test(ua)) return 'Mac';
  if (/Windows/.test(ua)) return 'Windows PC';
  return '当前设备';
}
async function loadAdminAuthConfig() {
  const note = document.getElementById('aasFallbackNote');
  try {
    const cfg = await api('/__zy/admin/auth/config');
    ADMIN_AUTH = (cfg && typeof cfg === 'object') ? cfg : {};
    if (note) note.classList.add('hidden');
  } catch (e) {
    ADMIN_AUTH = ADMIN_AUTH || {};
    if (note) note.classList.remove('hidden');
  }
  renderAdminAuth(ADMIN_AUTH);
}
function renderAdminAuth(cfg) {
  cfg = cfg || {};
  noteStepUpUntil(cfg.stepup_valid_until);
  const badges = [];
  const twoFa = Boolean(cfg.two_fa_active || cfg.totp_enabled || (cfg.passkeys || []).length);
  badges.push(twoFa ? '<span class="badge b-ok">2FA 已开启</span>' : '<span class="badge b-warn">未开启 2FA</span>');
  if (cfg.admin_host) badges.push(`<span class="badge b-dim mono">${escAttr(cfg.admin_host)}</span>`);
  if (stepUpActive()) badges.push(`<span class="badge b-info tnum">高危验证剩余 ${Math.max(1, Math.ceil((STEPUP_UNTIL - Date.now() / 1000) / 60))} 分钟</span>`);
  const bEl = document.getElementById('aasBadges');
  if (bEl) bEl.innerHTML = badges.join('');

  const pwNote = document.getElementById('aasPwNote');
  if (pwNote) {
    pwNote.textContent = stepUpActive()
      ? '高危验证有效期内，可直接修改密码（仍建议填写当前密码）。'
      : (cfg.has_custom_password ? '修改密码属于高危操作，提交时可能需要完成二次验证。' : '当前使用部署时的初始密码，建议尽快设置自定义密码。');
  }

  const dEl = document.getElementById('aasDiscordStatus');
  if (dEl) {
    dEl.innerHTML = cfg.admin_discord_id
      ? `<span class="badge b-ok">已绑定</span> <b>@${escAttr(cfg.admin_discord_username || '未知用户')}</b> <span class="mono muted">(${escAttr(cfg.admin_discord_id)})</span>`
      : '<span class="badge b-dim">未绑定</span> 绑定后可在登录页使用本人 Discord 一键验证进入后台。';
  }
  const dIn = document.getElementById('aasDiscordId');
  if (dIn && document.activeElement !== dIn) dIn.value = cfg.admin_discord_id || '';
  const unb = document.getElementById('aasDiscordUnbindBtn');
  if (unb) unb.disabled = !cfg.admin_discord_id;

  const tBadge = document.getElementById('aasTotpBadge');
  if (tBadge) { tBadge.className = 'badge ' + (cfg.totp_enabled ? 'b-ok' : 'b-dim'); tBadge.textContent = cfg.totp_enabled ? '已启用' : '未启用'; }
  const tDis = document.getElementById('aasTotpDisableBtn');
  if (tDis) tDis.classList.toggle('hidden', !cfg.totp_enabled);

  const list = document.getElementById('aasPkList');
  const pks = Array.isArray(cfg.passkeys) ? cfg.passkeys : [];
  if (list) {
    list.innerHTML = pks.length ? pks.map(pk => `<div class="aas-pk-row">
        <div class="aas-pk-main">
          <span class="aas-pk-name" title="${escAttr(pk.name || pk.id)}">${escAttr(pk.name || '未命名 Passkey')}</span>
          <span class="aas-pk-meta">添加于 ${zyTs(pk.created_at)} · 最近使用 ${zyTs(pk.last_used_at)}</span>
        </div>
        <button class="btn btn-red btn-sm" type="button" data-cid="${escAttr(pk.id)}" onclick="deleteAdminPasskey(this.dataset.cid)">删除</button>
      </div>`).join('') : '<div class="aas-note">暂无已注册的 Passkey，添加后可在登录页刷脸 / 指纹一键进入。</div>';
  }
  const nameIn = document.getElementById('aasPkName');
  if (nameIn && !nameIn.value) nameIn.value = guessDeviceName();
  const ver = document.getElementById('aasSessVer');
  if (ver) ver.textContent = cfg.trusted_sessions_ver != null ? String(cfg.trusted_sessions_ver) : '--';
}

async function changeAdminPassword() {
  const cur = document.getElementById('aasCurPw').value;
  const n1 = document.getElementById('aasNewPw').value;
  const n2 = document.getElementById('aasNewPw2').value;
  if (!n1 || n1.length < 10) { toast('新密码至少 10 位'); return; }
  if (n1 !== n2) { toast('两次输入的新密码不一致'); return; }
  if (!cur && !stepUpActive()) { toast('请输入当前密码'); return; }
  const btn = document.getElementById('aasPwBtn');
  btn.disabled = true;
  try {
    await api('/__zy/admin/auth/password', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ current_password: cur, new_password: n1 })
    });
    ['aasCurPw', 'aasNewPw', 'aasNewPw2'].forEach(id => { document.getElementById(id).value = ''; });
    toast('管理员密码已更新');
    loadAdminAuthConfig();
  } catch (e) { toast(e.message); }
  finally { btn.disabled = false; }
}
async function startAdminDiscordBind() {
  try {
    if (!ADMIN_AUTH) await loadAdminAuthConfig();
    const cfg = ADMIN_AUTH || {};
    if (cfg.two_fa_active && !stepUpActive()) {
      const methods = [];
      if (cfg.totp_enabled) methods.push('totp');
      if (Array.isArray(cfg.passkeys) && cfg.passkeys.length) methods.push('passkey');
      const ok = await ensureStepUp(methods);
      if (!ok) return;
    }
    window.location.href = '/auth/discord/admin-bind';
  } catch (e) { toast(e.message || '二次验证已取消'); }
}
async function postAdminDiscord(id, okMsg) {
  try {
    await api('/__zy/admin/auth/discord', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ admin_discord_id: id })
    });
    toast(okMsg);
    loadAdminAuthConfig();
  } catch (e) { toast(e.message); }
}
function saveAdminDiscord() {
  const id = String(document.getElementById('aasDiscordId').value || '').trim();
  if (!/^[0-9]{15,22}$/.test(id)) { toast('请输入有效的 Discord User ID（15~22 位数字）'); return; }
  postAdminDiscord(id, '管理员 Discord 绑定已保存');
}
function unbindAdminDiscord() {
  if (!confirm('确认解绑管理员 Discord？解绑后将无法使用 Discord 通道登录后台。')) return;
  postAdminDiscord('', '已解绑管理员 Discord');
}

let ADMIN_TOTP_SECRET = '';
async function setupAdminTotp() {
  const btn = document.getElementById('aasTotpSetupBtn');
  btn.disabled = true;
  try {
    const j = await api('/__zy/admin/auth/totp/setup', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
    });
    ADMIN_TOTP_SECRET = j.secret || '';
    document.getElementById('aasTotpQr').innerHTML = j.qr_svg || '<span class="aas-note">未返回二维码</span>';
    document.getElementById('aasTotpSecret').textContent = ADMIN_TOTP_SECRET || '--';
    const link = document.getElementById('aasTotpUri');
    link.href = j.otpauth_uri || '#';
    link.classList.toggle('hidden', !j.otpauth_uri);
    document.getElementById('aasTotpCode').value = '';
    document.getElementById('aasTotpSetup').classList.remove('hidden');
    setTimeout(() => document.getElementById('aasTotpCode').focus(), 80);
  } catch (e) { toast(e.message); }
  finally { btn.disabled = false; }
}
function copyAdminTotpSecret() {
  if (!ADMIN_TOTP_SECRET) return;
  navigator.clipboard.writeText(ADMIN_TOTP_SECRET).then(() => toast('已复制 TOTP 密钥')).catch(() => toast('复制失败，请手动选择复制'));
}
async function enableAdminTotp() {
  const code = String(document.getElementById('aasTotpCode').value || '').replace(/[^0-9]/g, '');
  if (code.length !== 6) { toast('请输入密码 App 中显示的 6 位验证码'); return; }
  const btn = document.getElementById('aasTotpEnableBtn');
  btn.disabled = true;
  try {
    await api('/__zy/admin/auth/totp/enable', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code })
    });
    document.getElementById('aasTotpSetup').classList.add('hidden');
    ADMIN_TOTP_SECRET = '';
    toast('TOTP 已启用');
    loadAdminAuthConfig();
  } catch (e) { toast(e.message); }
  finally { btn.disabled = false; }
}
async function disableAdminTotp() {
  if (!confirm('确认停用 TOTP 动态验证码？')) return;
  try {
    await api('/__zy/admin/auth/totp/disable', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
    });
    toast('TOTP 已停用');
    loadAdminAuthConfig();
  } catch (e) { toast(e.message); }
}

function zyPkCreate(o) {
  // authenticatorSelection / residentKey / userVerification are passed through untouched from the server
  const publicKey = Object.assign({}, o, { challenge: zyB64uToBuf(o.challenge) });
  if (o.user) publicKey.user = Object.assign({}, o.user, { id: zyB64uToBuf(o.user.id) });
  if (Array.isArray(o.excludeCredentials)) publicKey.excludeCredentials = o.excludeCredentials.map(c => Object.assign({}, c, { id: zyB64uToBuf(c.id) }));
  return navigator.credentials.create({ publicKey });
}
function zyPkNeedsCompat(e) {
  const name = e && e.name;
  return name === 'UnknownError' || name === 'NotSupportedError' || /credential manager/i.test(String((e && e.message) || ''));
}
function zyPkErrZh(e) {
  const name = (e && e.name) || '';
  const msg = String((e && e.message) || '');
  if (name === 'NotAllowedError') return '已取消 Passkey 操作或等待超时，请重试';
  if (name === 'InvalidStateError') return '本设备已注册过 Passkey，无需重复添加';
  if (name === 'NotSupportedError' || name === 'UnknownError' || /credential manager/i.test(msg)) {
    return '当前设备系统凭据管理器不支持本机指纹，可尝试点击「硬件密钥 / 扫码」、更换浏览器，或使用动态验证码';
  }
  if (name === 'SecurityError') return '当前连接不满足 Passkey 安全要求（需 HTTPS 且域名与后台一致）';
  if (name === 'AbortError') return 'Passkey 操作已中断，请重试';
  return msg || 'Passkey 添加失败';
}
async function registerAdminPasskey(attachment = 'platform', btnEl = null) {
  if (!window.PublicKeyCredential || !navigator.credentials) { toast('当前浏览器不支持 Passkey'); return; }
  attachment = attachment === 'cross-platform' ? 'cross-platform' : 'platform';
  const name = String(document.getElementById('aasPkName').value || '').trim() || guessDeviceName();
  const btn = btnEl || document.getElementById('aasPkAddBtn');
  btn.disabled = true;
  const fetchRegOptions = att => api('/__zy/admin/auth/passkey/register/options', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name, attachment: att })
  }).then(zyPkOptions);
  try {
    let cred;
    try {
      cred = await zyPkCreate(await fetchRegOptions(attachment));
    } catch (e1) {
      if (attachment === 'platform' && zyPkNeedsCompat(e1)) {
        toast('本机凭据管理器不兼容，正在以兼容模式重试...');
        cred = await zyPkCreate(await fetchRegOptions('platform_compat'));
      } else {
        throw e1;
      }
    }
    if (!cred) throw new Error('未创建 Passkey 凭据');
    const transports = (cred.response && typeof cred.response.getTransports === 'function') ? cred.response.getTransports() : [];
    await api('/__zy/admin/auth/passkey/register/verify', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name,
        credential: {
          id: cred.id, rawId: zyBufToB64u(cred.rawId), type: cred.type,
          response: {
            attestationObject: zyBufToB64u(cred.response.attestationObject),
            clientDataJSON: zyBufToB64u(cred.response.clientDataJSON),
            transports,
          },
        },
      })
    });
    toast(`已添加 Passkey：${name}`);
    loadAdminAuthConfig();
  } catch (e) {
    toast(zyPkErrZh(e));
  } finally { btn.disabled = false; }
}
async function deleteAdminPasskey(credId) {
  if (!credId || !confirm('确认删除该 Passkey？删除后该设备将无法使用通行密钥登录。')) return;
  try {
    await api(`/__zy/admin/auth/passkey/${encodeURIComponent(credId)}`, { method: 'DELETE' });
    toast('Passkey 已删除');
    loadAdminAuthConfig();
  } catch (e) { toast(e.message); }
}
async function revokeAdminSessions() {
  if (!confirm('确认注销所有已信任的手机和电脑？这些设备下次登录需重新完成二步验证。')) return;
  try {
    await api('/__zy/admin/auth/revoke-sessions', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
    });
    toast('已注销所有已信任设备');
    loadAdminAuthConfig();
  } catch (e) { toast(e.message); }
}

async function initCsrf() {
  try {
    const z = await fetch('/__zy/admin/csrf', { credentials: 'same-origin', cache: 'no-store' }).then(r => r.json());
    if (z && z.csrf) CSRF = z.csrf;
  } catch {}
  readCsrfCookie();
}
async function logoutAdmin() {
  await api('/__gateway/logout', { method: 'POST' });
  window.location.href = '/login';
}

/* ==================== 1. ACCOUNTS (GGGateway Accounts.kt Card Pattern) ==================== */
var _addAccUserToggled = false;
function setAddAccountSection(open) {
  var sec = document.getElementById('addAccountSection');
  var btn = document.getElementById('addAccountToggle');
  var lbl = document.getElementById('addAccountToggleLbl');
  if (!sec) return;
  sec.classList.toggle('open', !!open);
  if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  if (lbl) lbl.textContent = open ? '收起添加' : '添加账号';
}
function toggleAddAccountSection() {
  var sec = document.getElementById('addAccountSection');
  _addAccUserToggled = true;
  setAddAccountSection(!(sec && sec.classList.contains('open')));
}
let _ACC_VIEW = 'quota';
let _ACC_SHOW_UNUSED = true;
let _ACC_EXPANDED = new Set();
window._ACC_MATRIX = null;
function setAccountsView(view) {
  _ACC_VIEW = view === 'quota' ? 'quota' : 'accounts';
  const a = document.getElementById('accSegList');
  const b = document.getElementById('accSegQuota');
  const va = document.getElementById('accountsViewList');
  const vb = document.getElementById('accountsViewQuota');
  if (a) { a.classList.toggle('active', _ACC_VIEW === 'accounts'); a.setAttribute('aria-selected', _ACC_VIEW === 'accounts' ? 'true' : 'false'); }
  if (b) { b.classList.toggle('active', _ACC_VIEW === 'quota'); b.setAttribute('aria-selected', _ACC_VIEW === 'quota' ? 'true' : 'false'); }
  if (va) va.classList.toggle('hidden', _ACC_VIEW !== 'accounts');
  if (vb) vb.classList.toggle('hidden', _ACC_VIEW !== 'quota');
  if (_ACC_VIEW === 'quota' && window._ACC_MATRIX) renderPoolQuotaView(window._ACC_MATRIX);
}
function toggleUnusedQuotaModels() {
  _ACC_SHOW_UNUSED = !_ACC_SHOW_UNUSED;
  if (window._ACC_MATRIX) renderPoolQuotaView(window._ACC_MATRIX);
}
function togglePqExpand(m) {
  if (_ACC_EXPANDED.has(m)) _ACC_EXPANDED.delete(m);
  else _ACC_EXPANDED.add(m);
  if (window._ACC_MATRIX) renderPoolQuotaView(window._ACC_MATRIX);
}
function renderPoolQuotaView(mat) {
  const host = document.getElementById('matrixTable');
  const sel = document.getElementById('rotatorStrategySel');
  const bar = document.getElementById('pqUnusedBar');
  if (!host) return;
  if (mat && mat.strategy && sel) sel.value = mat.strategy;
  const models = (mat && Array.isArray(mat.models)) ? mat.models : [];
  const accs = (mat && Array.isArray(mat.accounts)) ? mat.accounts : [];
  const totals = (mat && mat.pool_totals) || {};
  const labels = (mat && mat.model_labels) || {};
  if (!models.length || !accs.length) {
    if (bar) bar.classList.add('hidden');
    host.innerHTML = `<div class="empty-state"><div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div><div class="empty-title">暂无全池额度数据</div><div class="empty-sub">添加并启用 Google 账号后自动汇总各模型总池。</div></div>`;
    return;
  }
  const items = models.map(m => {
    const pt = totals[m] || null;
    let used = 0, limit = 0, tokUsed = 0, tokLim = 0, availAccs = 0, reqTier = '';
    const perAcc = [];
    for (const acc of accs) {
      const c = (acc.models || {})[m] || {};
      perAcc.push({ acc, c });
      if (c.supported === false) { if (!reqTier && c.required_tier) reqTier = c.required_tier; continue; }
      used += Number(c.used || 0);
      limit += Number(c.limit || 0);
      tokUsed += Number(c.tokens_used || 0);
      tokLim += Number(c.token_limit || 0);
      if (c.available !== false && acc.enabled && !acc.session_expired) availAccs++;
    }
    if (pt) {
      if (pt.used != null) used = Number(pt.used);
      if (pt.limit != null) limit = Number(pt.limit);
      if (pt.tokens_used != null) tokUsed = Number(pt.tokens_used);
      if (pt.token_limit != null) tokLim = Number(pt.token_limit);
      if (pt.available_accounts != null) availAccs = Number(pt.available_accounts);
    }
    const rem = pt && pt.remaining != null ? Number(pt.remaining) : Math.max(0, limit - used);
    return { m, label: labels[m] || m, used, limit, rem, tokUsed, tokLim, availAccs, reqTier, perAcc };
  });
  const unusedCount = items.filter(x => x.used === 0 && x.limit > 0).length;
  if (bar) {
    bar.classList.toggle('hidden', unusedCount === 0);
    const lbl = document.getElementById('pqUnusedLbl');
    const arr = document.getElementById('pqUnusedArrow');
    if (lbl) lbl.textContent = _ACC_SHOW_UNUSED ? `收起 ${unusedCount} 个未使用的模型` : `展开 ${unusedCount} 个未使用的模型`;
    if (arr) arr.textContent = _ACC_SHOW_UNUSED ? '▾' : '▸';
  }
  const visible = _ACC_SHOW_UNUSED ? items : items.filter(x => !(x.used === 0 && x.limit > 0));
  host.innerHTML = visible.map(x => {
    const unsupported = x.limit <= 0;
    const reqPct = x.limit > 0 ? Math.min(100, (x.used / x.limit) * 100) : 0;
    const tokPct = x.tokLim > 0 ? Math.min(100, (x.tokUsed / x.tokLim) * 100) : 0;
    const reqCls = reqPct >= 95 ? 'err' : (reqPct >= 75 ? 'warn' : '');
    const tokCls = tokPct >= 95 ? 'err' : (tokPct >= 75 ? 'warn' : '');
    let remTxt = '不可用', remCls = 'dim';
    if (unsupported) { remTxt = x.reqTier ? `需 ${x.reqTier}` : '不可用'; remCls = 'dim'; }
    else if (x.used === 0) { remTxt = `未使用 ${x.rem}`; remCls = 'ok'; }
    else if (x.rem <= 0 || x.availAccs <= 0) { remTxt = `剩余 ${x.rem}`; remCls = 'err'; }
    else if (reqPct >= 75) { remTxt = `剩余 ${x.rem}`; remCls = 'warn'; }
    else { remTxt = `剩余 ${x.rem}`; remCls = 'ok'; }
    const exp = _ACC_EXPANDED.has(x.m);
    const accRows = x.perAcc.map(({ acc, c }) => {
      const em = acc.email || acc.name || acc.account_id || '--';
      const t = String(acc.tier || 'Free');
      const tCls = t.toLowerCase().includes('ultra') ? 'b-ultra' : (t.toLowerCase() === 'pro' ? 'b-info' : 'b-dim');
      let st = '';
      if (acc.session_expired) st = '需重登';
      else if (!acc.enabled) st = '已停用';
      else if (c.supported === false) st = '不支持';
      else if (Number(c.cooldown_remaining || 0) > 0) st = `冷却 ${c.cooldown_remaining}s`;
      else st = `${c.used || 0}/${c.limit || 0}${c.token_limit > 0 ? ` · ${fmtTok(c.tokens_used)}/${fmtTok(c.token_limit)}` : ''}`;
      return `<div class="pq-acc-row">
        <div class="pq-acc-left"><span class="badge ${tCls}">${escAttr(t)}</span><span class="pq-acc-email mono" title="${escAttr(em)}">${escAttr(em)}</span></div>
        <span class="pq-acc-stat">${escAttr(st)}</span>
      </div>`;
    }).join('');
    return `<div class="pq-row${exp ? ' expanded' : ''}">
      <button type="button" class="pq-row-btn" onclick="togglePqExpand('${escAttr(x.m)}')" aria-expanded="${exp ? 'true' : 'false'}">
        <div class="pq-top">
          <span class="pq-name mono" title="${escAttr(x.m)}">${escAttr(x.label)}</span>
          <span class="pq-rem-wrap"><span class="pq-rem ${remCls}">${escAttr(remTxt)}</span><svg class="pq-chev" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg></span>
        </div>
        <div class="pq-gauges">
          <div class="pq-gauge">
            <div class="pq-g-lbl"><span>次数</span><b>${x.used} / ${x.limit}</b></div>
            <div class="pq-track"><div class="pq-fill ${reqCls}" style="width:${reqPct.toFixed(1)}%"></div></div>
          </div>
          <div class="pq-gauge">
            <div class="pq-g-lbl"><span>Token</span><b>${fmtTok(x.tokUsed)} / ${fmtTok(x.tokLim)}</b></div>
            <div class="pq-track"><div class="pq-fill ${tokCls}" style="width:${tokPct.toFixed(1)}%"></div></div>
          </div>
        </div>
      </button>
      <div class="pq-detail">${accRows}</div>
    </div>`;
  }).join('');
}
let _POOL_CAP_LAST = { queue_timeout_sec: 45 };
function togglePoolCapacityCard(force) {
  const body = document.getElementById('poolCapBody');
  const btn = document.getElementById('capToggleBtn');
  if (!body || !btn) return;
  const open = typeof force === 'boolean' ? force : body.classList.contains('hidden');
  body.classList.toggle('hidden', !open);
  btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  btn.textContent = open ? '收起' : '展开';
}
function renderPoolCapacity(res) {
  if (!res || typeof res !== 'object') return;
  const c = res.capacity || {};
  const rt = res.runtime || {};
  _POOL_CAP_LAST = Object.assign({ queue_timeout_sec: 45 }, c);
  const setVal = (id, v) => { const el = document.getElementById(id); if (el && v != null) el.value = String(v); };
  setVal('cap_resident_workers', c.resident_workers ?? 2);
  setVal('cap_max_workers', c.max_workers ?? 4);
  setVal('cap_startup_concurrency', c.startup_concurrency ?? 2);
  setVal('cap_per_account_concurrency', c.per_account_concurrency ?? 4);
  setVal('cap_strategy', c.strategy || 'per_model_round_robin');
  setVal('cap_switch_max_retries', c.switch_max_retries ?? 3);
  setVal('cap_quota_exhausted_switch_limit', c.quota_exhausted_switch_limit ?? 0);
  setVal('cap_min_switch_interval_sec', c.min_switch_interval_sec ?? 0);
  const sw = document.getElementById('cap_protect_ultra_tier');
  if (sw) sw.setAttribute('aria-checked', c.protect_ultra_tier === false ? 'false' : 'true');
  const sum = document.getElementById('poolCapSummary');
  if (sum) {
    const maxC = rt.max_concurrent_requests != null ? rt.max_concurrent_requests : '--';
    const actA = rt.active_accounts != null ? rt.active_accounts : '--';
    const inF = rt.in_flight_total != null ? rt.in_flight_total : '--';
    const tz = rt.proxy_timezone || 'Auto';
    sum.textContent = `最多同时处理 ${maxC} 路 · 可用 ${actA} 号 · 在途 ${inF} 路 · 指纹时区 ${tz}`;
  }
  const matSel = document.getElementById('rotatorStrategySel');
  if (matSel && c.strategy) matSel.value = c.strategy;
}
async function loadPoolCapacity() {
  try {
    const r = await api('/__zy/admin/pool-capacity');
    renderPoolCapacity(r);
  } catch {}
}
async function savePoolCapacity() {
  const btn = document.getElementById('capSaveBtn');
  if (btn) btn.disabled = true;
  const clamp = (id, min, max, fb) => {
    const n = Number(document.getElementById(id)?.value);
    if (!Number.isFinite(n)) return fb;
    return Math.max(min, Math.min(max, Math.round(n)));
  };
  const sw = document.getElementById('cap_protect_ultra_tier');
  const payload = {
    resident_workers: clamp('cap_resident_workers', 1, 16, 2),
    max_workers: clamp('cap_max_workers', 1, 24, 4),
    startup_concurrency: clamp('cap_startup_concurrency', 1, 8, 2),
    per_account_concurrency: clamp('cap_per_account_concurrency', 1, 10, 4),
    strategy: document.getElementById('cap_strategy')?.value || 'per_model_round_robin',
    switch_max_retries: clamp('cap_switch_max_retries', 1, 10, 3),
    quota_exhausted_switch_limit: Number(document.getElementById('cap_quota_exhausted_switch_limit')?.value || 0),
    min_switch_interval_sec: Number(document.getElementById('cap_min_switch_interval_sec')?.value || 0),
    queue_timeout_sec: Number(_POOL_CAP_LAST.queue_timeout_sec ?? 45),
    protect_ultra_tier: sw ? sw.getAttribute('aria-checked') === 'true' : true,
  };
  try {
    const r = await api('/__zy/admin/pool-capacity', {
      method: 'PUT', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
    });
    renderPoolCapacity(r);
    toast('容量与调度已生效');
  } catch (e) { toast('保存失败: ' + e.message); }
  finally { if (btn) btn.disabled = false; }
}
async function loadAccountsTab() {
  loadPoolCapacity();
  try {
    const d = await api('/__zy/admin/accounts');
    const accs = d.accounts || [];
    let mat = d.matrix || null;
    if (!mat) {
      try { const ov = await api('/__zy/admin/overview'); mat = ov && ov.matrix; } catch {}
    }
    window._ACC_MATRIX = mat || null;
    renderPoolQuotaView(window._ACC_MATRIX);
    const total = accs.length;
    const stateOf = a => a.health_state || (a.session_expired ? 'login_required' : (!a.enabled ? 'disabled' : (Number(a.cooldown_remaining || 0) > 0 ? 'cooldown' : 'healthy')));
    const okCount = accs.filter(a => stateOf(a) === 'healthy').length;
    const errCount = accs.filter(a => { const s = stateOf(a); return s === 'login_required' || s === 'verify_required'; }).length;
    const warnCount = Math.max(0, total - okCount - errCount);
    const todayCalls = accs.reduce((sum, a) => sum + Number(a.today_total_requests || 0), 0);

    document.getElementById('accAvailHero').textContent = String(okCount);
    document.getElementById('accTotalHero').textContent = `/ ${total} 可参与调度`;
    document.getElementById('accTodayHero').textContent = `今日 ${todayCalls} 次`;
    document.getElementById('accCountLabel').textContent = `共 ${total} 个账号`;
    if (!total) setAddAccountSection(true);
    else if (!_addAccUserToggled) setAddAccountSection(false);

    const bar = document.getElementById('accPoolBar');
    if (!total) {
      bar.innerHTML = '<div class="pool-seg" style="width:100%; background:var(--track);"></div>';
    } else {
      const segs = [];
      if (okCount) segs.push(`<div class="pool-seg" style="width:${(okCount/total)*100}%; background:var(--ok);"></div>`);
      if (warnCount) segs.push(`<div class="pool-seg" style="width:${(warnCount/total)*100}%; background:var(--warn);"></div>`);
      if (errCount) segs.push(`<div class="pool-seg" style="width:${(errCount/total)*100}%; background:var(--err);"></div>`);
      bar.innerHTML = segs.join('');
    }

    const box = document.getElementById('accountsContainer');
    if (!total) {
      box.innerHTML = `
        <div class="card">
          <div class="empty-state">
            <div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div>
            <div class="empty-title">黑猫打盹中 · 暂无 Google 账号</div>
            <div class="empty-sub">添加 Pro 或 Ultra 账号后自动按比例均衡调度，可使用上方「本地抓号」或「导入 Cookie」。</div>
          </div>
        </div>`;
      return;
    }

    box.innerHTML = '<div class="acc-grid">' + accs.map((a, idx) => {
      const t = (a.tier || 'Free');
      const tCls = t.toLowerCase().includes('ultra') ? 'b-ultra' : (t.toLowerCase() === 'pro' ? 'b-info' : 'b-dim');
      const cd = Number(a.cooldown_remaining || 0);
      const rr = Number(a.restricted_remaining || 0);
      const inFlight = Number(a.in_flight || 0);
      const reason = String(a.restricted_reason || '').trim();
      const hs = stateOf(a);
      let stDot = '<span class="dot-st dot-ok">在线可用</span>';
      let verifyNote = '';
      if (hs === 'verify_required') {
        stDot = `<span class="dot-st dot-err" title="${escAttr(reason)}">需网页验证</span>`;
        verifyNote = `<div class="acc-verify-hint">去 AI Studio 发消息验证后点清冷却${rr > 0 ? ` (${rr}s)` : ''}</div>`;
      } else if (hs === 'restricted') {
        stDot = `<span class="dot-st dot-warn" title="${escAttr(reason)}">受限${rr > 0 ? ` (${rr}s)` : ''}</span>`;
      } else if (hs === 'cooldown') {
        stDot = `<span class="dot-st dot-warn">限流冷却${cd > 0 ? ` (${cd}s)` : ''}</span>`;
      } else if (hs === 'login_required') {
        stDot = '<span class="dot-st dot-err">需重登</span>';
      } else if (hs === 'disabled') {
        stDot = '<span class="dot-st dot-warn">已停用</span>';
      } else {
        stDot = `<span class="dot-st dot-ok">在线可用${inFlight > 0 ? ` · 并发 ${inFlight}` : ''}</span>`;
      }
      const email = a.email || '';
      const title = (a.name && a.name !== 'Google') ? a.name : (email || a.id);
      return `
        <div class="acc-card">
          <div class="acc-top">
            <div class="acc-id-row">
              <span class="acc-idx tnum">${idx + 1}</span>
              <span class="acc-title" title="${escAttr(title)}">${escAttr(title)}</span>
              <span class="badge ${tCls}">${escAttr(t)}</span>
            </div>
            <button type="button" role="switch" class="g-switch" aria-checked="${a.enabled ? 'true' : 'false'}"
              title="${a.enabled ? '点击停用账号' : '点击启用账号'}"
              onclick="accAction('${escAttr(a.id)}','toggle')"></button>
          </div>
          <div class="row-flex" style="justify-content:space-between; min-width:0;">
            ${stDot}
            <span class="muted mono" style="font-size:0.74rem; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escAttr(a.id)}</span>
          </div>
          ${verifyNote}
          <div class="email-pill">
            <svg viewBox="0 0 24 24"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/></svg>
            <span class="em-txt mono">${escAttr(email || '邮箱待探测')}</span>
            ${email ? `<button class="icon-btn" type="button" title="复制邮箱" data-em="${escAttr(email)}" onclick="navigator.clipboard.writeText(this.dataset.em);toast('已复制邮箱')">
              <svg viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
            </button>` : ''}
          </div>
          <div class="row-flex" style="justify-content:space-between;">
            <div class="usage-strip tnum">
              <span class="muted">本周期调用</span>
              <b>${a.today_total_requests || 0} 次 · ${fmtTok(a.today_total_tokens)} tok</b>
            </div>
          </div>
          <div class="acc-acts">
            <button class="btn btn-tonal btn-sm" onclick="accAction('${escAttr(a.id)}','detect_tier')">测档位</button>
            <button class="btn btn-ghost btn-sm" onclick="accAction('${escAttr(a.id)}','clear_cooldown')">清冷却</button>
            <button class="btn btn-red btn-sm" onclick="if(confirm('确认删除该账号？'))accAction('${escAttr(a.id)}','delete')">删除</button>
          </div>
        </div>`;
    }).join('') + '</div>';
  } catch (e) { toast('读取账号池失败: ' + e.message); }
}
async function pasteImpCookies() {
  try {
    const txt = await navigator.clipboard.readText();
    if (!txt) return toast('剪贴板为空');
    document.getElementById('impAccCookies').value = txt;
    toast('已从剪贴板粘贴');
  } catch {
    toast('无法自动读取剪贴板，请长按手动粘贴');
  }
}
async function doImportAccounts() {
  const cookies = document.getElementById('impAccCookies').value.trim();
  const name_prefix = document.getElementById('impAccPrefix').value.trim() || 'Google';
  const auth_user = (document.getElementById('impAccAuthUser') ? document.getElementById('impAccAuthUser').value.trim() : '');
  if (!cookies) return toast('请先粘贴 Cookie');
  const btn = document.getElementById('btnDoImportAcc');
  btn.disabled = true; btn.textContent = '探测中...';
  try {
    const r = await api('/__zy/admin/accounts/probe-import', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ cookies, name_prefix, auth_user })
    });
    toast(`导入成功，共探测入库 ${r.imported_count || 0} 个 Google 账号`);
    document.getElementById('impAccCookies').value = '';
    if (document.getElementById('impAccAuthUser')) document.getElementById('impAccAuthUser').value = '';
    closeModal('modalImportAcc');
    loadAccountsTab();
  } catch (e) { toast('导入失败: ' + e.message); }
  finally { btn.disabled = false; btn.textContent = '开始探测并导入'; }
}
async function accAction(id, action) {
  try {
    await api(`/__zy/admin/accounts/${id}/action`, {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ action })
    });
    toast('操作已生效');
    loadAccountsTab();
  } catch (e) { toast(e.message); }
}

/* ==================== 2. KEYS ==================== */
/* ---------- Discord 社区成员：行选择 + 横向液态操作栏 ---------- */
const duSelectedIds = new Set();
let DU_USERS = new Map();
let DU_BUSY = false;
const DU_ACTION_LABELS = {
  extend: '续期', reverify: '复核', set_tier: '改档位', clear_ua_flags: '清告警',
  reset_key: '重置Key', ban: '封禁', unban: '解封',
};
function duSetTiers(tiers, users) {
  const sel = document.getElementById('duBatchTierSel');
  if (!sel) return;
  let ids = [];
  if (Array.isArray(tiers) && tiers.length) {
    ids = tiers.map(t => (t && typeof t === 'object') ? [String(t.id || t.tier_id || ''), String(t.name || t.label || t.id || t.tier_id || '')] : [String(t), String(t)]);
  } else {
    ids = [...new Set((users || []).map(u => String(u.tier_id || '')).filter(Boolean))].map(t => [t, t]);
  }
  ids = ids.filter(([id]) => id);
  const prev = sel.value;
  sel.innerHTML = '<option value="">选择档位</option>' + ids.map(([id, label]) =>
    `<option value="${escAttr(id)}">${escAttr(label === id ? id : label + ' (' + id + ')')}</option>`).join('');
  if (prev && ids.some(([id]) => id === prev)) sel.value = prev;
}
function syncDuSelectionUi() {
  const n = duSelectedIds.size;
  document.querySelectorAll('#dcUsersTable tr.du-row').forEach(tr => {
    const on = duSelectedIds.has(tr.dataset.did);
    tr.classList.toggle('selected', on);
    tr.setAttribute('aria-selected', on ? 'true' : 'false');
    const cb = tr.querySelector('.du-row-cb');
    if (cb) cb.checked = on;
  });
  const all = document.getElementById('duSelectAll');
  if (all) {
    const total = DU_USERS.size;
    all.checked = total > 0 && n === total;
    all.indeterminate = n > 0 && n < total;
  }
  const txt = document.getElementById('duSelText');
  if (txt) {
    if (!n) txt.textContent = '点击上方成员行或勾选框进行操作';
    else if (n === 1) {
      const u = DU_USERS.get([...duSelectedIds][0]) || {};
      txt.innerHTML = `已选 1 人 · <b>${escAttr(u.global_name || u.username || [...duSelectedIds][0])}</b>`;
    } else txt.textContent = `已选 ${n} 人`;
  }
  const clr = document.getElementById('duClearBtn');
  if (clr) clr.classList.toggle('hidden', !n);
  const bar = document.getElementById('duActionBar');
  if (bar) bar.classList.toggle('active', n > 0);
  document.querySelectorAll('#duActionBar [data-du-act]').forEach(el => {
    const singleOnly = el.hasAttribute('data-du-single');
    el.disabled = DU_BUSY || !n || (singleOnly && n !== 1);
  });
}
function duClearSelection() {
  duSelectedIds.clear();
  syncDuSelectionUi();
}
(function bindDuTable() {
  const tbl = document.getElementById('dcUsersTable');
  if (!tbl) return;
  tbl.addEventListener('change', e => {
    const t = e.target;
    if (!t) return;
    if (t.id === 'duSelectAll') {
      if (t.checked) DU_USERS.forEach((_, id) => duSelectedIds.add(id));
      else duSelectedIds.clear();
      syncDuSelectionUi();
    } else if (t.classList && t.classList.contains('du-row-cb')) {
      if (t.checked) duSelectedIds.add(t.dataset.did); else duSelectedIds.delete(t.dataset.did);
      syncDuSelectionUi();
    }
  });
  tbl.addEventListener('click', e => {
    const t = e.target;
    if (!t || !t.closest) return;
    if (t.closest('input, button, a, select, textarea, label')) return;
    const tr = t.closest('tr.du-row');
    if (!tr) return;
    const sel = window.getSelection ? String(window.getSelection()) : '';
    if (sel && sel.trim()) return;
    const id = tr.dataset.did;
    if (e.ctrlKey || e.metaKey || e.shiftKey) {
      if (duSelectedIds.has(id)) duSelectedIds.delete(id); else duSelectedIds.add(id);
    } else if (duSelectedIds.size === 1 && duSelectedIds.has(id)) {
      duSelectedIds.clear();
    } else {
      duSelectedIds.clear();
      duSelectedIds.add(id);
    }
    syncDuSelectionUi();
  });
})();
async function duBatch(action) {
  const n = duSelectedIds.size;
  if (!n || DU_BUSY || !DU_ACTION_LABELS[action]) return;
  const body = { discord_ids: [...duSelectedIds], action };
  if (action === 'set_tier') {
    const tier = (document.getElementById('duBatchTierSel') || {}).value || '';
    if (!tier) { toast('请先选择目标档位'); return; }
    body.tier_id = tier;
  } else if (action === 'reset_key') {
    if (!confirm(`确认为选中的 ${n} 位成员重置 Key？旧 Key 将立即失效，今日已用次数保留。`)) return;
  } else if (action === 'ban') {
    openBanReasonModal();
    return;
  }
  DU_BUSY = true;
  syncDuSelectionUi();
  try {
    const r = await api('/__zy/admin/discord-users/batch', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
    });
    const affected = r && (r.affected ?? r.updated ?? r.count);
    toast((r && r.message) || `已对 ${affected != null ? affected : n} 位成员执行「${DU_ACTION_LABELS[action]}」`);
    await loadKeysTab();
  } catch (e) { toast(e.message); }
  finally {
    DU_BUSY = false;
    syncDuSelectionUi();
  }
}
function duEditSingle() {
  if (duSelectedIds.size !== 1) { toast('编辑配额仅支持单选 1 位成员'); return; }
  const did = [...duSelectedIds][0];
  const u = DU_USERS.get(did) || {};
  openEditUser(did, u.global_name || u.username || did);
}

/* ---------- 封禁理由弹窗 ---------- */
function openBanReasonModal() {
  const n = duSelectedIds.size;
  if (!n) return;
  const t = document.getElementById('banTargetText');
  if (t) {
    if (n === 1) {
      const u = DU_USERS.get([...duSelectedIds][0]) || {};
      t.innerHTML = `即将封禁 <b>${escAttr(u.global_name || u.username || [...duSelectedIds][0])}</b>，封禁后自动归入「风险黑名单」。`;
    } else {
      t.innerHTML = `即将封禁 <b class="tnum">${n}</b> 位成员，封禁后自动归入「风险黑名单」。`;
    }
  }
  const inp = document.getElementById('banReasonInput');
  if (inp) inp.value = '';
  banSyncPills();
  openModal('modalBanReason');
  setTimeout(() => { if (inp) inp.focus(); }, 60);
}
function banPickReason(btn) {
  const inp = document.getElementById('banReasonInput');
  if (inp && btn) inp.value = btn.dataset.reason || '';
  banSyncPills();
}
function banSyncPills() {
  const v = String((document.getElementById('banReasonInput') || {}).value || '').trim();
  document.querySelectorAll('#banReasonPills .ban-pill').forEach(b => b.classList.toggle('active', b.dataset.reason === v));
}
async function confirmBan() {
  const ids = [...duSelectedIds];
  if (!ids.length || DU_BUSY) return;
  const reason = String((document.getElementById('banReasonInput') || {}).value || '').trim();
  const body = { discord_ids: ids, action: 'ban' };
  if (reason) body.ban_reason = reason;
  const btn = document.getElementById('banConfirmBtn');
  if (btn) btn.disabled = true;
  DU_BUSY = true;
  syncDuSelectionUi();
  try {
    const r = await api('/__zy/admin/discord-users/batch', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
    });
    closeModal('modalBanReason');
    ids.forEach(id => duSelectedIds.delete(id));
    duOptimisticSet(ids, true, reason);
    const affected = r && (r.affected ?? r.updated ?? r.count);
    toast(`已封禁 ${affected != null ? affected : ids.length} 人，已归入风险黑名单`);
    duRefreshBothPanels();
  } catch (e) { toast(e.message); }
  finally {
    if (btn) btn.disabled = false;
    DU_BUSY = false;
    syncDuSelectionUi();
  }
}

/* ---------- 风险黑名单：封禁名单（按理由分组） ---------- */
const BL = { users: [], reason: '__all__', selected: new Set(), busy: false };
function fmtBjtDate(d) {
  try {
    let date = d instanceof Date ? d : (d ? new Date(Number(d) > 1e12 ? Number(d) : Number(d) * 1000) : new Date());
    if (isNaN(date.getTime())) date = new Date();
    return new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(date);
  } catch { return ''; }
}
function bjtClockParts(date) {
  const out = {};
  try {
    new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
      .formatToParts(date).forEach(p => { out[p.type] = p.value; });
  } catch {}
  if (out.hour === '24') out.hour = '00';
  return out;
}
function fmtBjtTs(ts) {
  const n = Number(ts || 0);
  if (!n) return '--';
  try { return new Date((n > 1e12 ? n : n * 1000)).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }); } catch { return '--'; }
}
function blReasonOf(u) { return String((u && (u.ban_reason || u.banned_reason)) || '').trim() || '未填理由'; }
function blSetUsers(list) {
  BL.users = Array.isArray(list) ? list.filter(u => u && u.discord_id != null) : [];
  const ids = new Set(BL.users.map(u => String(u.discord_id)));
  BL.selected.forEach(id => { if (!ids.has(id)) BL.selected.delete(id); });
  if (BL.reason !== '__all__' && !BL.users.some(u => blReasonOf(u) === BL.reason)) BL.reason = '__all__';
  renderBlBanned();
}
function blPickReason(reason) {
  BL.reason = reason || '__all__';
  renderBlBanned();
}
function blVisibleUsers() {
  return BL.reason === '__all__' ? BL.users : BL.users.filter(u => blReasonOf(u) === BL.reason);
}
function renderBlBanned() {
  const box = document.getElementById('blBannedBox');
  if (!box) return;
  const cnt = document.getElementById('blBannedCount');
  if (cnt) cnt.textContent = `${BL.users.length} 人`;
  const counts = new Map();
  BL.users.forEach(u => { const r = blReasonOf(u); counts.set(r, (counts.get(r) || 0) + 1); });
  const pills = document.getElementById('blReasonPills');
  if (pills) {
    const sorted = [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
    pills.innerHTML = BL.users.length
      ? `<button type="button" class="bl-pill${BL.reason === '__all__' ? ' active' : ''}" data-reason="__all__" onclick="blPickReason(this.dataset.reason)">全部 (${BL.users.length})</button>` +
        sorted.map(([r, n]) => `<button type="button" class="bl-pill${BL.reason === r ? ' active' : ''}" data-reason="${escAttr(r)}" onclick="blPickReason(this.dataset.reason)">${escAttr(r)} (${n})</button>`).join('')
      : '';
  }
  if (!BL.users.length) {
    box.innerHTML = '<div class="empty-state"><div class="empty-cat-pad">__SLEEPY_CAT_SVG__</div><div class="empty-title">暂无封禁成员</div></div>';
    syncBlSelectionUi();
    return;
  }
  const rows = blVisibleUsers().map(u => {
    const did = String(u.discord_id);
    const on = BL.selected.has(did);
    return `<tr class="bl-row${on ? ' selected' : ''}" data-did="${escAttr(did)}">
      <td class="tc du-cb-col"><input type="checkbox" class="bl-row-cb du-cb" data-did="${escAttr(did)}"${on ? ' checked' : ''} aria-label="选择 ${escAttr(u.global_name || u.username || did)}" /></td>
      <td><b>${escAttr(u.global_name || u.username || did)}</b><div class="muted mono" style="font-size:0.75rem;">${escAttr(did)}</div></td>
      <td class="tc nowrap"><span class="badge b-primary">${escAttr(u.tier_id || '--')}</span></td>
      <td><span class="badge b-err">${escAttr(blReasonOf(u))}</span>${u.banned_at ? `<div class="muted tnum" style="font-size:0.72rem;">${escAttr(fmtBjtTs(u.banned_at))}</div>` : ''}</td>
      <td class="tc"><button type="button" class="btn btn-green btn-sm" data-did="${escAttr(did)}" onclick="event.stopPropagation(); blUnban([this.dataset.did])">解封</button></td>
    </tr>`;
  }).join('');
  box.innerHTML = `<div style="overflow-x:auto;"><table id="blBannedTable">
    <thead><tr><th class="tc du-cb-col"><input type="checkbox" id="blSelectAll" class="du-cb" aria-label="全选封禁成员" /></th><th>成员</th><th class="tc">档位</th><th>封禁理由</th><th class="tc">操作</th></tr></thead>
    <tbody>${rows || '<tr><td colspan="5" class="muted tc">该理由下暂无成员</td></tr>'}</tbody></table></div>`;
  syncBlSelectionUi();
}
function syncBlSelectionUi() {
  const visible = blVisibleUsers().map(u => String(u.discord_id));
  document.querySelectorAll('#blBannedBox tr.bl-row').forEach(tr => {
    const on = BL.selected.has(tr.dataset.did);
    tr.classList.toggle('selected', on);
    const cb = tr.querySelector('.bl-row-cb');
    if (cb) cb.checked = on;
  });
  const all = document.getElementById('blSelectAll');
  if (all) {
    const selVisible = visible.filter(id => BL.selected.has(id)).length;
    all.checked = visible.length > 0 && selVisible === visible.length;
    all.indeterminate = selVisible > 0 && selVisible < visible.length;
  }
  const n = BL.selected.size;
  const txt = document.getElementById('blSelText');
  if (txt) txt.textContent = n ? `已选 ${n} 人` : '勾选成员后可批量解封';
  const btn = document.getElementById('blBulkUnbanBtn');
  if (btn) btn.disabled = BL.busy || !n;
  const bar = document.getElementById('blBulkBar');
  if (bar) bar.classList.toggle('hidden', !BL.users.length);
}
(function bindBlBox() {
  const box = document.getElementById('blBannedBox');
  if (!box) return;
  box.addEventListener('change', e => {
    const t = e.target;
    if (!t) return;
    if (t.id === 'blSelectAll') {
      blVisibleUsers().forEach(u => { const id = String(u.discord_id); if (t.checked) BL.selected.add(id); else BL.selected.delete(id); });
      syncBlSelectionUi();
    } else if (t.classList && t.classList.contains('bl-row-cb')) {
      if (t.checked) BL.selected.add(t.dataset.did); else BL.selected.delete(t.dataset.did);
      syncBlSelectionUi();
    }
  });
  box.addEventListener('click', e => {
    const t = e.target;
    if (!t || !t.closest || t.closest('input, button, a, select, textarea, label')) return;
    const tr = t.closest('tr.bl-row');
    if (!tr) return;
    const sel = window.getSelection ? String(window.getSelection()) : '';
    if (sel && sel.trim()) return;
    const id = tr.dataset.did;
    if (BL.selected.has(id)) BL.selected.delete(id); else BL.selected.add(id);
    syncBlSelectionUi();
  });
})();
async function blUnban(ids) {
  ids = (ids || []).filter(Boolean);
  if (!ids.length || BL.busy) return;
  if (ids.length > 1 && !confirm(`确认解封选中的 ${ids.length} 位成员？解封后将回到「用户密钥 → 社区成员」。`)) return;
  BL.busy = true;
  syncBlSelectionUi();
  try {
    const r = await api('/__zy/admin/discord-users/batch', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ discord_ids: ids, action: 'unban' })
    });
    ids.forEach(id => BL.selected.delete(id));
    duOptimisticSet(ids, false);
    const affected = r && (r.affected ?? r.updated ?? r.count);
    toast(`已解封 ${affected != null ? affected : ids.length} 人，已回到社区成员`);
    duRefreshBothPanels();
  } catch (e) { toast(e.message); }
  finally { BL.busy = false; syncBlSelectionUi(); }
}
function blUnbanSelected() { blUnban([...BL.selected]); }
async function loadBlacklistBanned(d) {
  if (d && Array.isArray(d.banned_users)) { blSetUsers(d.banned_users); return; }
  try {
    const k = await api('/__zy/admin/keys-overview');
    blSetUsers(((k && k.discord_users) || []).filter(u => u && u.is_banned === true));
  } catch (e) { renderBlBanned(); }
}

let DU_LAST = null;
async function loadKeysTab() {
  try {
    const d = await api('/__zy/admin/keys-overview');
    DU_LAST = d;
    renderKeysOverview(d);
  } catch (e) { toast(e.message); }
}
function duOptimisticSet(ids, banned, reason) {
  const set = new Set((ids || []).map(String));
  if (!set.size) return;
  if (DU_LAST && Array.isArray(DU_LAST.discord_users)) {
    DU_LAST.discord_users.forEach(u => {
      if (!set.has(String(u.discord_id))) return;
      u.is_banned = banned;
      if (banned) { u.ban_reason = reason || u.ban_reason || ''; u.banned_at = Date.now() / 1000; }
    });
    renderKeysOverview(DU_LAST);
  }
  if (!banned) {
    blSetUsers(BL.users.filter(u => !set.has(String(u.discord_id))));
  } else if (!DU_LAST) {
    const extra = [...set].map(id => Object.assign({}, DU_USERS.get(id) || { discord_id: id }, { is_banned: true, ban_reason: reason || '', banned_at: Date.now() / 1000 }));
    blSetUsers(BL.users.filter(u => !set.has(String(u.discord_id))).concat(extra));
  }
}
function duRefreshBothPanels() {
  Promise.all([loadKeysTab(), loadSecurityTab()]).catch(e => console.warn('panel refresh failed', e));
}
function renderKeysOverview(d) {
  try {
    const duAll = d.discord_users || [];
    const duList = duAll.filter(u => !u.is_banned);
    const bannedUsers = duAll.filter(u => u.is_banned);
    blSetUsers(bannedUsers);
    const headStat = document.getElementById('duHeadStat');
    if (headStat) {
      headStat.innerHTML = `<span class="muted tnum">正常 ${duList.length} 人</span>` +
        (bannedUsers.length ? `<button type="button" class="du-banned-pill tnum" onclick="showTab('blacklist')">已封禁 ${bannedUsers.length} 人 →</button>` : '');
    }
    DU_USERS = new Map(duList.map(u => [String(u.discord_id), u]));
    duSelectedIds.forEach(id => { if (!DU_USERS.has(id)) duSelectedIds.delete(id); });
    duSetTiers(d.tiers, duList);
    const uRows = duList.map(u => {
      const tu = u.today_usage || {};
      const uText = Object.entries(tu).filter(([k]) => k !== '__total__').map(([k,v]) => `${k}:${v}`).join(' ') || '0';
      const revoked = u.guild_status === 'revoked';
      const actOk = Boolean(u.activation_active);
      const actUntil = u.activated_until ? fmtBjtDate(u.activated_until) : '';
      const flagCnt = Number(u.ua_flag_count || 0);
      const ipCnt = Number(u.recent_ips_count || 0);
      const penStacks = Number(u.penalty_stacks || 0);
      const frozen = Boolean(u.application_frozen);
      const guildHtml = revoked
        ? `<span class="badge b-err" title="${escAttr(u.revoke_reason || '身份已吊销')}">已吊销</span>${u.revoke_reason ? `<div class="muted" style="font-size:0.72rem;">${escAttr(u.revoke_reason)}</div>` : ''}`
        : `<span class="badge b-ok">在群有效</span>${u.has_oauth_token ? '<div class="muted" style="font-size:0.72rem;">支持复核</div>' : ''}`;
      const actHtml = actOk
        ? `<span class="badge b-primary">饭票有效</span>${actUntil ? `<div class="muted tnum" style="font-size:0.72rem;">至 ${escAttr(actUntil)}</div>` : ''}`
        : `<span class="badge b-warn">待续期</span>`;
      const debuffHtml = frozen
        ? `<span class="badge b-err" title="${escAttr(u.freeze_reason || '')}">冻结 (${penStacks}层)</span>`
        : (penStacks > 0 ? `<span class="badge b-warn">${penStacks} 层 DEBUFF</span>` : '<span class="badge b-dim">0 层</span>');
      const secHtml = `${flagCnt > 0 ? `<span class="badge b-err" title="${escAttr(u.last_flagged_ua || '')}">UA告警 ${flagCnt}</span>` : '<span class="badge b-dim">正常</span>'}<div class="muted tnum" style="font-size:0.72rem;">IP ${ipCnt}</div>`;
      const did = String(u.discord_id);
      const isSel = duSelectedIds.has(did);
      return `<tr class="du-row${isSel ? ' selected' : ''}" data-did="${escAttr(did)}" aria-selected="${isSel}">
        <td class="tc du-cb-col"><input type="checkbox" class="du-row-cb du-cb" data-did="${escAttr(did)}" aria-label="选择 ${escAttr(u.global_name || u.username)}"${isSel ? ' checked' : ''} /></td>
        <td><b>${escAttr(u.global_name || u.username)}</b><div class="muted mono" style="font-size:0.76rem;">${escAttr(u.discord_id)}</div></td>
        <td class="tc nowrap"><span class="badge b-primary">${escAttr(u.tier_id)}</span></td>
        <td class="mono">${escAttr(uText)}</td>
        <td class="tc nowrap">${escAttr(u.custom_rpm_limit ?? '默认')}</td>
        <td class="tc nowrap">${guildHtml}</td>
        <td class="tc nowrap">${actHtml}</td>
        <td class="tc nowrap">${debuffHtml}</td>
        <td class="tc nowrap">${secHtml}</td>
        <td class="tc nowrap">${u.is_banned ? '<span class="badge b-err">已封禁</span>' : '<span class="badge b-ok">正常</span>'}</td>
      </tr>`;
    }).join('');
    document.getElementById('dcUsersTable').innerHTML =
      '<thead><tr><th class="tc du-cb-col"><input type="checkbox" id="duSelectAll" class="du-cb" aria-label="全选成员" /></th><th>Discord 成员</th><th class="tc">档位</th><th>今日已用</th><th class="tc">RPM</th><th class="tc">群身份</th><th class="tc">饭票</th><th class="tc">DEBUFF / 冻结</th><th class="tc">UA/IP</th><th class="tc">账号状态</th></tr></thead><tbody>' +
      (uRows || '<tr><td colspan="10" class="muted tc">暂无 Discord 领取记录</td></tr>') + '</tbody>';
    syncDuSelectionUi();

    window._KEYS_BY_ID = {};
    const kRows = (d.keys || []).map(k => {
      window._KEYS_BY_ID[k.id] = k;
      const stCls = k.status_label === 'active' ? 'b-ok' : (k.status_label === 'disabled' ? 'b-warn' : 'b-err');
      const isManual = k.owner_type === 'manual' || !k.discord_id;
      return `<tr>
        <td><b>${escAttr(k.name)}</b><div class="muted mono" style="font-size:0.76rem;">${escAttr(k.owner_type)} · ${escAttr(k.key_preview)}</div></td>
        <td class="tc nowrap">
          <div class="row-flex jc">
            <button type="button" role="switch" class="g-switch" aria-checked="${k.enabled ? 'true' : 'false'}"
              onclick="toggleKeyField(${k.id}, 'enabled', ${!k.enabled})" title="启停该 Key"></button>
            <span class="badge ${stCls}">${escAttr(k.status_label)}</span>
          </div>
        </td>
        <td class="tc nowrap">${k.total_used} / ${k.total_limit < 0 ? '∞' : k.total_limit}</td>
        <td class="tc nowrap">
          <button class="btn ${k.save_payload ? 'btn-ghost' : 'btn-tonal'} btn-sm" onclick="toggleKeyField(${k.id}, 'save_payload', ${!k.save_payload})">
            ${k.save_payload ? '存正文' : '隐私隔离'}
          </button>
        </td>
        <td class="tc"><div class="row-flex jc">
          ${isManual ? `<button class="btn btn-ghost btn-sm" onclick="openKeyModal(window._KEYS_BY_ID[${k.id}])">编辑</button>` : ''}
          <button class="btn btn-tonal btn-sm" data-kv="${escAttr(k.key_value)}" onclick="navigator.clipboard.writeText(this.dataset.kv);toast('已复制 Key')">复制</button>
          <button class="btn btn-red btn-sm" onclick="deleteKey(${k.id})">删除</button>
        </div></td>
      </tr>`;
    }).join('');
    document.getElementById('allKeysTable').innerHTML =
      '<thead><tr><th>Key 备注</th><th class="tc">启用状态</th><th class="tc">累计用量</th><th class="tc">隐私策略</th><th class="tc">操作</th></tr></thead><tbody>' +
      (kRows || '<tr><td colspan="5" class="muted tc">暂无 API Key</td></tr>') + '</tbody>';
  } catch (e) { toast(e.message); }
}
const MK_DEFAULT_BUCKETS = [
  ['pg-gemini-4-carbon', 0],
  ['pg-gemini-4-neon', 0],
  ['pg-gemini-3.1-pro-preview', 0],
  ['pg-gemini-4-hydrogen', 0],
  ['pg-gemini-helium', 0],
  ['pg-gemini-3.8-flash', 0],
];
const MK_DEFAULT_VAL_MAP = Object.fromEntries(MK_DEFAULT_BUCKETS);
function mkShortModelLabel(bid) {
  return String(bid || '')
    .replace(/^pg-gemini-/, '')
    .replace(/-preview$/, '');
}
function mkResolvedBuckets() {
  const list = [];
  const seen = new Set();
  const live = Array.isArray(window._BUCKETS) ? window._BUCKETS.filter(b => b && b.enabled !== false && b.id) : [];
  for (const b of live) {
    const id = String(b.id);
    if (!seen.has(id)) { seen.add(id); list.push(id); }
  }
  for (const [id] of MK_DEFAULT_BUCKETS) {
    if (!seen.has(id)) { seen.add(id); list.push(id); }
  }
  return list;
}
function renderMkBucketsGrid(valuesMap, isEdit) {
  const grid = document.getElementById('mkBucketsGrid');
  if (!grid) return;
  const ids = mkResolvedBuckets();
  const ov = (valuesMap && typeof valuesMap === 'object') ? valuesMap : {};
  grid.innerHTML = ids.map(bid => {
    let val;
    if (isEdit) val = ov[bid] != null ? Number(ov[bid]) : 0;
    else val = ov[bid] != null ? Number(ov[bid]) : (MK_DEFAULT_VAL_MAP[bid] != null ? MK_DEFAULT_VAL_MAP[bid] : 0);
    if (!Number.isFinite(val)) val = 0;
    return `<div><label class="fld" title="${escAttr(bid)}">${escAttr(mkShortModelLabel(bid))} 日额</label><input type="number" data-mk-bucket="${escAttr(bid)}" value="${val}" /></div>`;
  }).join('');
}
async function openKeyModal(keyObj = null) {
  if (!Array.isArray(window._BUCKETS) || !window._BUCKETS.length) {
    try {
      const tr = await api('/__zy/admin/tier-reference');
      if (tr && Array.isArray(tr.buckets)) window._BUCKETS = tr.buckets;
    } catch {}
  }
  const isEdit = Boolean(keyObj && keyObj.id != null);
  document.getElementById('mkEditKeyId').value = isEdit ? String(keyObj.id) : '';
  document.getElementById('mkModalTitle').textContent = isEdit ? '编辑独立 Key' : '签发手工独立 Key';
  document.getElementById('mkSubmitBtn').textContent = isEdit ? '保存修改' : '创建并复制 Key';
  const expWrap = document.getElementById('mkExpWrap');
  if (expWrap) expWrap.classList.toggle('hidden', isEdit);
  document.getElementById('mkName').value = isEdit ? (keyObj.name || '') : '';
  document.getElementById('mkRpm').value = isEdit ? String(keyObj.rpm_override != null ? keyObj.rpm_override : 10) : '10';
  document.getElementById('mkTotal').value = isEdit ? String(keyObj.total_limit != null ? keyObj.total_limit : -1) : '-1';
  document.getElementById('mkExpHours').value = '';
  const am = isEdit ? (Array.isArray(keyObj.allowed_models) ? keyObj.allowed_models.join(', ') : String(keyObj.allowed_models || '')) : '';
  document.getElementById('mkModels').value = am;
  renderMkBucketsGrid(isEdit ? keyObj.bucket_limits_override : null, isEdit);
  openModal('modalNewKey');
}
function mkParseNum(el, fb) {
  if (!el) return fb;
  const raw = String(el.value).trim();
  if (raw === '') return fb;
  const n = Number(raw);
  return Number.isFinite(n) ? n : fb;
}
async function createManualKey() {
  const editId = document.getElementById('mkEditKeyId') ? document.getElementById('mkEditKeyId').value.trim() : '';
  const expH = document.getElementById('mkExpHours').value;
  const models = document.getElementById('mkModels').value.split(',').map(s => s.trim()).filter(Boolean);
  const limits = {};
  document.querySelectorAll('#mkBucketsGrid input[data-mk-bucket]').forEach(inp => {
    const bid = inp.getAttribute('data-mk-bucket');
    if (bid) limits[bid] = mkParseNum(inp, 0);
  });
  const body = {
    name: document.getElementById('mkName').value.trim() || 'friend',
    bucket_limits_override: limits,
    rpm_override: mkParseNum(document.getElementById('mkRpm'), 10),
    total_limit: mkParseNum(document.getElementById('mkTotal'), -1),
    allowed_models: models,
  };
  try {
    if (editId) {
      await api(`/__zy/admin/keys/${encodeURIComponent(editId)}`, {
        method: 'PATCH', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
      });
      toast('已保存独立 Key 修改');
    } else {
      body.expires_in_hours = expH ? Number(expH) : null;
      const r = await api('/__zy/admin/keys', {
        method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
      });
      await navigator.clipboard.writeText(r.key.key_value).catch(() => {});
      toast('已创建并复制: ' + r.key.key_preview);
    }
    closeModal('modalNewKey');
    loadKeysTab();
  } catch (e) { toast(e.message); }
}
function openEditUser(did, name) {
  document.getElementById('euDiscordId').value = did;
  document.getElementById('editUserTitle').textContent = `调整「${name}」个人额度`;
  openModal('modalEditUser');
}
async function saveUserQuota() {
  const did = document.getElementById('euDiscordId').value;
  const proVal = Number(document.getElementById('euPro').value || 25);
  const flashVal = Number(document.getElementById('euFlash').value || 50);
  try {
    await api(`/__zy/admin/discord-users/${did}`, {
      method: 'PATCH', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({
        custom_bucket_limits: {
          'pg-gemini-4-carbon': Number(document.getElementById('eu4C').value || 25),
          'pg-gemini-4-neon': Number(document.getElementById('eu4N').value || 25),
          'pg-gemini-helium': Number(document.getElementById('eu4He').value || 50),
          'pg-gemini-4-hydrogen': Number(document.getElementById('eu4H').value || 50),
          'pg-gemini-3.1-pro-preview': proVal,
          'pg-gemini-3.8-flash': flashVal,
        },
        custom_rpm_limit: Number(document.getElementById('euRpm').value || 10),
      })
    });
    toast('已保存单人额度覆写');
    closeModal('modalEditUser');
    loadKeysTab();
  } catch (e) { toast(e.message); }
}
async function toggleKeyField(id, field, val) {
  try {
    await api(`/__zy/admin/keys/${id}`, {
      method: 'PATCH', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ [field]: val })
    });
    loadKeysTab();
  } catch (e) { toast(e.message); }
}
async function deleteKey(id) {
  if (!confirm('确认删除该 Key？')) return;
  try { await api(`/__zy/admin/keys/${id}`, { method: 'DELETE' }); loadKeysTab(); }
  catch (e) { toast(e.message); }
}
async function toggleBan(did, ban) {
  try {
    await api(`/__zy/admin/discord-users/${did}`, {
      method: 'PATCH', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ is_banned: ban })
    });
    loadKeysTab();
  } catch (e) { toast(e.message); }
}

/* ==================== 3. MODELS, LOTTERY, BUCKETS & INDEPENDENT UPSTREAMS ==================== */
/* --- 四锅抽签调控面板：pill 控件、开窗时刻编辑、可交互锅次卡片 --- */
const LOT_UI = { lot: null, editIdx: -1, seedOpen: new Set(), bonusOpen: false };
const LOT_FIELD = {
  minutes: 'lot_window_minutes', safety: 'lot_pool_safety_ratio', alpha: 'lot_weight_alpha',
  pity: 'lot_pity_multiplier', penalty: 'lot_penalty_factor',
};
const LOT_PRESETS = {
  minutes: [[15, '15 分钟'], [30, '30 分钟'], [45, '45 分钟'], [60, '60 分钟']],
  safety: [[0.70, '70%'], [0.85, '85%'], [0.95, '95%'], [1.00, '100% 推荐']],
  alpha: [[0.8, '0.8 温和'], [1.2, '1.2 标准'], [1.8, '1.8 抑大额']],
  pity: [[1.0, '1.0x 关'], [1.25, '1.25x'], [1.5, '1.5x 强']],
  penalty: [[0.7, '0.7x 轻'], [0.5, '0.5x'], [0.3, '0.3x 严']],
};
const LOT_ICON_CHECK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12 5 5 9-10"/></svg>';
function lotEl(id) { return document.getElementById(id); }

function setLotMode(on) {
  const el = lotEl('lot_enabled');
  if (el) el.value = on ? '1' : '0';
  syncLotUi();
}
function setLotPreset(key, val) {
  const el = lotEl(LOT_FIELD[key]);
  if (el) el.value = String(val);
  syncLotUi();
}
function stepLotMinutes(delta) {
  const el = lotEl('lot_window_minutes');
  if (!el) return;
  el.value = String(Math.max(5, Math.min(180, (Number(el.value) || 30) + delta)));
  syncLotUi();
}
function renderLotPills(key) {
  const host = lotEl('lotPills_' + key);
  const field = lotEl(LOT_FIELD[key]);
  if (!host || !field) return;
  const cur = Number(field.value);
  host.innerHTML = LOT_PRESETS[key].map(([v, label]) =>
    `<button type="button" class="lot-pill${Math.abs(cur - v) < 1e-6 ? ' active' : ''}" onclick="setLotPreset('${key}', ${v})">${label}</button>`
  ).join('');
}

function lotNormTime(v) {
  const m = String(v || '').trim().match(/^([0-9]{1,2}):([0-9]{2})/);
  if (!m) return '';
  const h = Math.min(23, Number(m[1]));
  const mi = Math.min(59, Number(m[2]));
  return String(h).padStart(2, '0') + ':' + String(mi).padStart(2, '0');
}
function lotTimes() {
  const el = lotEl('lot_window_times_bjt');
  return String((el && el.value) || '').split(',').map(t => t.trim()).filter(Boolean);
}
function setLotTimes(arr) {
  const el = lotEl('lot_window_times_bjt');
  if (el) el.value = arr.join(',');
}
function renderLotTimeChips() {
  const host = lotEl('lotTimeChips');
  if (!host) return;
  const ts = lotTimes();
  host.innerHTML = ts.map((t, i) => {
    if (LOT_UI.editIdx === i) {
      return `<span class="lot-chip editing"><span>第${i + 1}锅</span><input type="time" id="lotTimeEdit" value="${escAttr(lotNormTime(t) || '12:00')}" onkeydown="if(event.key==='Enter'){event.preventDefault();commitLotTime(${i});}else if(event.key==='Escape'){cancelLotTimeEdit();}" /><button type="button" class="lot-chip-x" title="确定" aria-label="确定" onclick="commitLotTime(${i})">${LOT_ICON_CHECK}</button></span>`;
    }
    const only = ts.length <= 1;
    return `<span class="lot-chip"><button type="button" class="lot-chip-main" title="点击修改开窗时刻" onclick="editLotTime(${i})">第${i + 1}锅 <b>${escAttr(t)}</b></button><button type="button" class="lot-chip-x" title="${only ? '至少保留一锅' : '移除该锅'}" aria-label="移除第${i + 1}锅" ${only ? 'disabled' : ''} onclick="removeLotTime(${i})">&times;</button></span>`;
  }).join('');
  if (LOT_UI.editIdx >= 0) {
    const inp = lotEl('lotTimeEdit');
    if (inp) inp.focus();
  }
}
function editLotTime(i) { LOT_UI.editIdx = i; renderLotTimeChips(); }
function cancelLotTimeEdit() { LOT_UI.editIdx = -1; renderLotTimeChips(); }
function commitLotTime(i) {
  const inp = lotEl('lotTimeEdit');
  const v = lotNormTime(inp && inp.value);
  const ts = lotTimes();
  if (v && i >= 0 && i < ts.length) { ts[i] = v; setLotTimes(ts); }
  LOT_UI.editIdx = -1;
  renderLotTimeChips();
}
function removeLotTime(i) {
  const ts = lotTimes();
  if (ts.length <= 1) { toast('至少保留一锅'); return; }
  ts.splice(i, 1);
  setLotTimes(ts);
  LOT_UI.editIdx = -1;
  renderLotTimeChips();
}
function addLotTime() {
  const ts = lotTimes();
  const last = lotNormTime(ts[ts.length - 1]) || '11:00';
  const h = (Number(last.slice(0, 2)) + 1) % 24;
  ts.push(String(h).padStart(2, '0') + ':' + last.slice(3));
  setLotTimes(ts);
  LOT_UI.editIdx = ts.length - 1;
  renderLotTimeChips();
}
function applyLotTimePreset(str) {
  setLotTimes(String(str).split(','));
  LOT_UI.editIdx = -1;
  renderLotTimeChips();
}

function syncLotUi() {
  const enabledEl = lotEl('lot_enabled');
  const on = !enabledEl || enabledEl.value === '1';
  const a = lotEl('lotModeOnBtn');
  const b = lotEl('lotModeOffBtn');
  if (a) { a.classList.toggle('active', on); a.setAttribute('aria-pressed', on ? 'true' : 'false'); }
  if (b) { b.classList.toggle('active', !on); b.setAttribute('aria-pressed', on ? 'false' : 'true'); }
  const notice = lotEl('lotFixedNotice');
  if (notice) notice.classList.toggle('hidden', on);
  const params = lotEl('lotParamsSection');
  if (params) { params.classList.toggle('dim', !on); params.setAttribute('aria-disabled', on ? 'false' : 'true'); }
  Object.keys(LOT_PRESETS).forEach(renderLotPills);
  renderLotTimeChips();
}

function toggleLotBonusPicker(force) {
  LOT_UI.bonusOpen = typeof force === 'boolean' ? force : !LOT_UI.bonusOpen;
  const pk = lotEl('lotBonusPicker');
  if (pk) pk.classList.toggle('hidden', !LOT_UI.bonusOpen);
  const btn = lotEl('lotBonusBtn');
  if (btn) btn.setAttribute('aria-expanded', LOT_UI.bonusOpen ? 'true' : 'false');
}

async function lotWindowAction(idx, action) {
  if (action === 'settle_now' && !confirm(`确认立即截止第 ${idx} 锅报名并执行公平加权开奖？`)) return;
  try {
    const r = await api(`/__zy/admin/lottery/windows/${encodeURIComponent(idx)}/action`, {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ action })
    });
    toast(r.message || (action === 'open_now' ? `已提前开放第 ${idx} 锅` : `第 ${idx} 锅已截止并完成开奖`));
    loadModelsTab();
  } catch (e) { toast(e.message); }
}
function toggleLotSeed(idx) {
  const key = String(idx);
  if (LOT_UI.seedOpen.has(key)) LOT_UI.seedOpen.delete(key); else LOT_UI.seedOpen.add(key);
  renderLotWindows();
}
function lotCopy(text, label) {
  const done = () => toast(label || '已复制');
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done).catch(() => toast('复制失败，请手动选择复制'));
  } else {
    toast('当前浏览器不支持自动复制，请手动选择复制');
  }
}
function renderLotWindows() {
  const grid = lotEl('lotAdminWindowsGrid');
  const lot = LOT_UI.lot;
  if (!grid || !lot) return;
  const wins = lot.windows || [];
  const apps = lot.today_applications || [];
  const grants = lot.today_grants || [];
  grid.innerHTML = wins.map(w => {
    const idx = Number(w.window_idx);
    const isOpen = w.state === 'open';
    const isSettled = Boolean(w.settled || w.state === 'settled');
    const stCls = isOpen ? 'b-primary' : (isSettled ? 'b-ok' : 'b-dim');
    const stTxt = isOpen ? '报名中' : (isSettled ? '已开奖' : '待开放');
    const title = w.is_bonus ? `加开锅 · ${w.label_bjt || ''}` : `第 ${idx} 锅 · ${w.label_bjt || ''}`;
    const sub = w.server_seed ? `种子 ${String(w.server_seed).slice(0, 10)}…` : (w.seed_hash ? `封印 ${String(w.seed_hash).slice(0, 10)}…` : '--');
    const expanded = isSettled && LOT_UI.seedOpen.has(String(idx));
    let act = '';
    if (isOpen) act = `<button type="button" class="btn btn-primary btn-sm" onclick="lotWindowAction(${idx}, 'settle_now')">立即截止开奖</button>`;
    else if (isSettled) act = `<button type="button" class="btn btn-ghost btn-sm" aria-expanded="${expanded}" onclick="toggleLotSeed(${idx})">${expanded ? '收起种子' : '开奖种子'}</button>`;
    else act = `<button type="button" class="btn btn-tonal btn-sm" onclick="lotWindowAction(${idx}, 'open_now')">立即提前开锅</button>`;
    let seedPanel = '';
    if (expanded) {
      const wApps = apps.filter(a => Number(a.window_idx) === idx);
      const applied = w.applied_count ?? w.applied ?? wApps.length;
      const won = w.won_count ?? w.won ?? wApps.filter(a => a.status === 'won').length;
      const granted = w.granted_total ?? w.granted ?? grants.filter(g => Number(g.window_idx) === idx).reduce((sum, g) => sum + Number(g.granted_quota || 0), 0);
      const row = (k, v, label) => v ? `<div class="lot-seed-row"><span class="k"><span>${k}</span><button type="button" class="lot-copy" data-v="${escAttr(v)}" onclick="lotCopy(this.dataset.v, '${label}')">复制</button></span><code class="mono">${escAttr(v)}</code></div>` : '';
      seedPanel = `<div class="lot-seed">
        ${row('公开种子 server_seed', w.server_seed || '', '已复制开奖种子')}
        ${row('种子封印 SHA-256', w.seed_hash || '', '已复制种子封印')}
        ${(!w.server_seed && !w.seed_hash) ? '<span class="muted" style="font-size:0.72rem;">本锅未返回种子数据</span>' : ''}
        <div class="lot-seed-sum">
          <div><b>${Number(applied) || 0}</b><span>报名</span></div>
          <div><b>${Number(won) || 0}</b><span>中签</span></div>
          <div><b>${Number(granted) || 0}</b><span>发放额度</span></div>
        </div>
      </div>`;
    }
    return `<div class="kpi lot-win${isOpen ? ' open' : ''}">
      <div class="lbl"><span class="kpi-title">${escAttr(title)}</span></div>
      <div class="val" style="font-size:0.95rem;"><span class="badge ${stCls}">${stTxt}</span></div>
      <div class="kpi-sub mono" title="${escAttr(w.server_seed || w.seed_hash || '')}">${escAttr(sub)}</div>
      <div class="kpi-act">${act}</div>
      ${seedPanel}
    </div>`;
  }).join('');
}

function renderAdminLotteryPanel(lot) {
  if (!lot) return;
  const cfg = lot.config || {};
  document.getElementById('lot_enabled').value = cfg.enabled ? '1' : '0';
  document.getElementById('lot_window_times_bjt').value = cfg.window_times_bjt || '16:00,20:00,00:00,10:00';
  document.getElementById('lot_window_minutes').value = cfg.window_minutes ?? 30;
  document.getElementById('lot_pool_safety_ratio').value = cfg.pool_safety_ratio ?? 1.0;
  document.getElementById('lot_weight_alpha').value = cfg.weight_alpha ?? 1.2;
  document.getElementById('lot_pity_multiplier').value = cfg.pity_multiplier ?? 1.25;
  document.getElementById('lot_penalty_factor').value = cfg.penalty_factor ?? 0.5;
  LOT_UI.lot = lot;
  LOT_UI.editIdx = -1;
  syncLotUi();

  const openW = lot.current_open_window;
  const nextW = lot.next_window;
  const settleBtn = document.getElementById('lotSettleBtn');
  const settleHint = document.getElementById('lotSettleHint');
  if (settleBtn) {
    settleBtn.disabled = !openW;
    settleBtn.title = openW ? `提前截止第 ${openW.window_idx} 锅并立即开奖` : '当前无正在报名的锅次';
  }
  if (settleHint) settleHint.classList.toggle('hidden', Boolean(openW));
  document.getElementById('lotAdminStatusSummary').textContent = openW
    ? `当前开窗：第 ${openW.window_idx} 锅 (${openW.label_bjt}) · 剩余 ${Math.ceil((openW.remaining_seconds || 0) / 60)} 分钟`
    : (nextW ? `下一锅：第 ${nextW.window_idx} 锅 (${nextW.label_bjt})` : `今日全部已开奖 (北京时间 ${lot.bjt_date || fmtBjtDate()})`);

  renderLotWindows();

  const apps = lot.today_applications || [];
  const grants = lot.today_grants || [];
  document.getElementById('lotActivityCounts').textContent = `${apps.length} 报名 · ${grants.length} 中签`;
  const appStMap = { pending: ['b-primary', '待开奖'], won: ['b-ok', '已中签'], lost: ['b-dim', '未中签'], cancelled: ['b-dim', '已撤回'], disqualified: ['b-err', '取消资格'] };
  document.getElementById('lotAppsTable').innerHTML =
    '<thead><tr><th class="tc">锅次</th><th>成员</th><th class="tc">模型池</th><th class="tc">申请量</th><th class="tc">权重</th><th class="tc">中签量</th><th class="tc">状态</th></tr></thead><tbody>' +
    (apps.map(a => {
      const [cls, txt] = appStMap[a.status] || ['b-dim', a.status];
      const wVal = Number(a.final_weight || a.weight_preview || 0).toFixed(3);
      return `<tr>
        <td class="tc nowrap"><span class="badge b-dim">第${a.window_idx}锅</span></td>
        <td><b>${escAttr(a.global_name || a.username)}</b><div class="muted mono" style="font-size:0.73rem;">${escAttr(a.discord_id)}</div></td>
        <td class="tc nowrap"><span class="badge b-primary">${escAttr(a.bucket_id)}</span></td>
        <td class="tc tnum nowrap">${a.requested_quota}</td>
        <td class="tc tnum nowrap">${wVal}</td>
        <td class="tc tnum nowrap"><b>${a.granted_quota || 0}</b></td>
        <td class="tc nowrap"><span class="badge ${cls}">${txt}</span></td>
      </tr>`;
    }).join('') || '<tr><td colspan="7" class="muted tc">今日暂无报名记录</td></tr>') + '</tbody>';

  document.getElementById('lotGrantsTable').innerHTML =
    '<thead><tr><th class="tc">锅次</th><th>成员</th><th class="tc">模型池</th><th class="tc">已用 / 发放</th><th class="tc">退回</th><th class="tc">水字告警</th><th class="tc">状态</th></tr></thead><tbody>' +
    (grants.map(g => `<tr>
      <td class="tc nowrap"><span class="badge b-dim">${g.window_idx > 0 ? '第' + g.window_idx + '锅' : '直发'}</span></td>
      <td><b>${escAttr(g.global_name || g.username)}</b><div class="muted mono" style="font-size:0.73rem;">${escAttr(g.discord_id)}</div></td>
      <td class="tc nowrap"><span class="badge b-primary">${escAttr(g.bucket_id)}</span></td>
      <td class="tc tnum nowrap">${g.used_valid} / ${g.granted_quota}</td>
      <td class="tc tnum nowrap">${g.returned_quota || 0}</td>
      <td class="tc tnum nowrap">${g.junk_strikes > 0 ? `<span class="badge b-err">${g.junk_strikes}</span>` : '<span class="muted">0</span>'}</td>
      <td class="tc nowrap"><span class="badge ${g.status === 'active' ? 'b-ok' : 'b-dim'}">${escAttr(g.status)}</span></td>
    </tr>`).join('') || '<tr><td colspan="7" class="muted tc">今日暂无饭票发放记录</td></tr>') + '</tbody>';
}

async function saveLotteryConfig() {
  const payload = {
    enabled: document.getElementById('lot_enabled').value === '1',
    window_times_bjt: document.getElementById('lot_window_times_bjt').value.trim(),
    window_minutes: Number(document.getElementById('lot_window_minutes').value || 30),
    pool_safety_ratio: Number(document.getElementById('lot_pool_safety_ratio').value || 1.0),
    weight_alpha: Number(document.getElementById('lot_weight_alpha').value || 1.2),
    pity_multiplier: Number(document.getElementById('lot_pity_multiplier').value || 1.25),
    penalty_factor: Number(document.getElementById('lot_penalty_factor').value || 0.5),
  };
  try {
    const r = await api('/__zy/admin/lottery/config', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
    });
    toast('已保存四锅抽签配置');
    if (r.activity) renderAdminLotteryPanel(r.activity);
    else loadModelsTab();
  } catch (e) { toast(e.message); }
}

async function openBonusLotteryWindow(mins) {
  const duration_minutes = Math.max(5, Math.min(180, Number(mins) || 30));
  toggleLotBonusPicker(false);
  try {
    const r = await api('/__zy/admin/lottery/bonus-window', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ duration_minutes, label: '临时加开' })
    });
    toast(r.message || `已临时加开 ${duration_minutes} 分钟摇号窗口`);
    loadModelsTab();
  } catch (e) { toast(e.message); }
}

async function settleLotteryNow() {
  const btn = document.getElementById('lotSettleBtn');
  if (btn && btn.disabled) { toast('当前无正在报名的锅次'); return; }
  if (!confirm('确认提前截止当前开窗并立即执行公平加权开奖？')) return;
  try {
    const r = await api('/__zy/admin/lottery/settle-now', { method: 'POST' });
    toast(r.message || '已提前截止并完成开奖');
    loadModelsTab();
  } catch (e) { toast(e.message); }
}

function openGrantDirectModal() {
  const sel = document.getElementById('gdBucketId');
  sel.innerHTML = (window._BUCKETS || []).map(b =>
    `<option value="${escAttr(b.id)}">${escAttr(b.display_name || b.id)}</option>`
  ).join('');
  document.getElementById('gdDiscordId').value = '';
  document.getElementById('gdQuota').value = '20';
  openModal('modalGrantDirect');
}

async function submitGrantDirect() {
  const discord_id = document.getElementById('gdDiscordId').value.trim();
  const bucket_id = document.getElementById('gdBucketId').value;
  const quota = Number(document.getElementById('gdQuota').value || 20);
  if (!discord_id || !bucket_id) return toast('请填写 Discord ID 并选择模型池');
  try {
    await api('/__zy/admin/lottery/grant-direct', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ discord_id, bucket_id, quota })
    });
    toast(`已向 ${discord_id} 直发 ${bucket_id} (${quota} 次)`);
    closeModal('modalGrantDirect');
    loadModelsTab();
  } catch (e) { toast(e.message); }
}

async function loadModelsTab() {
  try {
    const [d, upRes, lotRes] = await Promise.all([
      api('/__zy/admin/tier-reference'),
      api('/__zy/admin/upstreams').catch(() => ({ upstreams: [] })),
      api('/__zy/admin/lottery/overview').catch(() => null),
    ]);
    window._BUCKETS = d.buckets || [];
    renderAdminLotteryPanel(lotRes);
    const lotPoolMap = {};
    if (lotRes && Array.isArray(lotRes.pools)) {
      lotRes.pools.forEach(p => { if (p && p.id) lotPoolMap[p.id] = p; });
    }
    document.getElementById('bucketsGrid').innerHTML = window._BUCKETS.map((b, idx) => {
      const fullTitle = b.display_name || b.id;
      const shortTitle = shortBucketTitle(b.display_name, b.id);
      const minC = b.min_claim ?? 10;
      const maxC = b.max_claim ?? 30;
      const ov = b.daily_pool_override ?? -1;
      const lp = lotPoolMap[b.id] || null;
      const resv = lp ? Number(lp.manual_reserved_quota || 0) : 0;
      const basePoolText = ov >= 0 ? `每日总池: ${ov} (手动)` : (lp && lp.daily_pool_total != null ? `每日总池: ${lp.daily_pool_total}` : '每日总池: 自动 100%');
      const poolText = resv > 0 ? `${basePoolText} · 已扣独立Key ${resv}` : basePoolText;
      const tipText = `${fullTitle}｜固定日额 ${b.default_daily_limit < 0 ? '不限' : b.default_daily_limit}｜匹配关键词：${(b.match_patterns || []).join(', ') || b.id}`;
      return `<div class="kpi bucket-card">
        <div class="lbl" title="${escAttr(fullTitle)}">
          <span class="kpi-title">${escAttr(shortTitle)}</span>
          <span class="tip" tabindex="0" data-tip="${escAttr(tipText)}">?</span>
        </div>
        <div class="val">${escAttr(minC)}~${escAttr(maxC)}<span class="val-unit">次起申</span></div>
        <div class="kpi-sub">${escAttr(poolText)}</div>
        <div class="kpi-act">
          <button class="btn btn-tonal btn-sm" onclick="editBucket(window._BUCKETS[${idx}])">编辑池参数</button>
        </div>
      </div>`;
    }).join('');

    const cntBadge = document.getElementById('liveModelCountBadge');
    if (d.live_model_count > 0) {
      cntBadge.textContent = `AI Studio 实时同步 (${d.live_model_count} 个在线模型)`;
      cntBadge.className = 'badge b-primary';
    } else {
      cntBadge.textContent = '配置基准表';
      cntBadge.className = 'badge b-dim';
    }
    window._TIER_REF_DATA = d;
    renderTierQuotaPanel(d);

    renderUpstreamsList(upRes.upstreams || []);
  } catch (e) { toast(e.message); }
}
let _TQ_TIER = 'pro';
let _TQ_EXPANDED = new Set();
function setTierRefTab(tier) {
  _TQ_TIER = ['free', 'pro', 'ultra'].includes(tier) ? tier : 'pro';
  [['tqSegFree', 'free'], ['tqSegPro', 'pro'], ['tqSegUltra', 'ultra']].forEach(([id, k]) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.classList.toggle('active', k === _TQ_TIER);
    el.setAttribute('aria-selected', k === _TQ_TIER ? 'true' : 'false');
  });
  if (window._TIER_REF_DATA) renderTierQuotaPanel(window._TIER_REF_DATA);
}
function toggleTqExpand(id) {
  if (_TQ_EXPANDED.has(id)) _TQ_EXPANDED.delete(id);
  else _TQ_EXPANDED.add(id);
  if (window._TIER_REF_DATA) renderTierQuotaPanel(window._TIER_REF_DATA);
}
function fmtTierQuotaVal(r, tier) {
  const obj = r && r.tiers && (r.tiers[tier] ?? r.tiers[tier.toUpperCase()] ?? r.tiers[tier[0].toUpperCase() + tier.slice(1)]);
  if (obj != null) {
    if (typeof obj === 'object') {
      if (obj.supported === false) return { text: '不可用', na: true };
      const lim = obj.limit ?? obj.requests ?? obj.daily_requests;
      const tok = obj.token_limit ?? obj.tokens ?? obj.daily_tokens;
      if (lim == null && tok == null) {
        const s = String(obj.text || obj.label || '').trim();
        return s ? { text: s, na: s === '—' || s === '-' || s === '不可用' } : { text: '未知', na: true };
      }
      const parts = [];
      if (lim != null) parts.push(`次数 ${Number(lim).toLocaleString()}`);
      if (tok != null) parts.push(`Token ${Number(tok).toLocaleString()}`);
      return { text: parts.join(' · '), na: false };
    }
    const s = String(obj).trim();
    if (!s || s === '—' || s === '-') return { text: '不可用', na: true };
    return { text: s, na: false };
  }
  const raw = String((r && r[tier]) ?? '').trim();
  if (!raw || raw === '—' || raw === '-') return { text: '不可用', na: true };
  if (/未知|unknown/i.test(raw)) return { text: '未知', na: true };
  const m = raw.match(/(\d+)\s*次\s*\/\s*([\d.]+\s*[KMGT]?)\s*tok/i);
  if (m) return { text: `次数 ${m[1]} · Token ${m[2]}`, na: false };
  return { text: raw, na: false };
}
function renderTierQuotaPanel(d) {
  const rows = (d && Array.isArray(d.reference_rows)) ? d.reference_rows : [];
  const cntEl = document.getElementById('tqPoolStat');
  const subEl = document.getElementById('tqSubHead');
  const listEl = document.getElementById('tierRefTable');
  const tierLabel = _TQ_TIER === 'ultra' ? 'Ultra' : (_TQ_TIER === 'free' ? 'Free' : 'Pro');
  const rawCounts = (d && d.account_tier_counts) || {};
  const parts = [];
  for (const [k, label] of [['ultra', 'Ultra'], ['pro', 'Pro'], ['free', 'Free']]) {
    const n = Number(rawCounts[k] ?? rawCounts[label] ?? rawCounts[k.toUpperCase()] ?? 0);
    if (n > 0) parts.push(`${label} ×${n}`);
  }
  if (cntEl) cntEl.textContent = parts.length ? `当前号池：${parts.join(' · ')}` : '当前号池：暂无启用账号';
  if (subEl) subEl.textContent = `${tierLabel} · ${rows.length} 个模型`;
  if (!listEl) return;
  if (!rows.length) {
    listEl.innerHTML = `<div class="muted tc" style="padding:18px 10px;">暂无模型配额基准</div>`;
    return;
  }
  listEl.innerHTML = rows.map(r => {
    const id = String(r.model_id || r.family || '');
    const exp = _TQ_EXPANDED.has(id);
    const cur = fmtTierQuotaVal(r, _TQ_TIER);
    const fVal = fmtTierQuotaVal(r, 'free').text;
    const pVal = fmtTierQuotaVal(r, 'pro').text;
    const uVal = fmtTierQuotaVal(r, 'ultra').text;
    const dotCls = r.live_discovered === false ? 'tq-dot off' : 'tq-dot';
    return `<div class="tq-item${exp ? ' expanded' : ''}">
      <button type="button" class="tq-row-btn" onclick="toggleTqExpand('${escAttr(id)}')" aria-expanded="${exp ? 'true' : 'false'}">
        <div class="tq-main">
          <div class="tq-name-line">
            <span class="${dotCls}" title="${r.live_discovered === false ? '未在线发现' : '在线'}"></span>
            <span class="tq-name mono" title="${escAttr(id)}">${escAttr(id)}</span>
          </div>
          <div class="tq-val${cur.na ? ' na' : ''}">${escAttr(cur.text)}</div>
        </div>
        <svg class="tq-arrow" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>
      </button>
      <div class="tq-detail">
        <div class="tq-meta-line">
          <span>思考档位：<b>${escAttr(r.thinking_levels || '--')}</b></span>
          ${r.upstream_id ? `<span>上游 ID：<b class="mono">${escAttr(r.upstream_id)}</b></span>` : ''}
          ${r.min_tier ? `<span>最低门槛：<b>${escAttr(r.min_tier)}</b></span>` : ''}
        </div>
        <div class="tq-tier-grid">
          <div class="tq-tier-box"><div class="k">Free</div><div class="v">${escAttr(fVal)}</div></div>
          <div class="tq-tier-box"><div class="k">Pro</div><div class="v">${escAttr(pVal)}</div></div>
          <div class="tq-tier-box"><div class="k">Ultra</div><div class="v">${escAttr(uVal)}</div></div>
        </div>
      </div>
    </div>`;
  }).join('');
}
function renderUpstreamsList(list) {
  window._UPSTREAMS = list;
  const box = document.getElementById('upstreamsBox');
  if (!list.length) {
    box.innerHTML = '<div class="muted">当前使用主账号池供电；如需接入 Claude Code OAuth、官方 API Key 或外部 OpenAI 兼容中转上游，点击右上角「新增上游」即可配置。</div>';
    return;
  }
  const scopeMap = { public: ['b-ok', '全站公开'], whitelist: ['b-info', '白名单'], admin_only: ['b-warn', '仅管理员/手工Key'] };
  const outMap = { direct: ['b-dim', 'VPS直连'], flclash: ['b-primary', 'FlClash锁IP'], custom_proxy: ['b-info', '自定义代理'] };
  box.innerHTML = list.map((u, idx) => {
    const mCount = Array.isArray(u.models) ? u.models.length : (u.model_count || 0);
    const [scCls, scTxt] = scopeMap[u.access_scope || 'public'] || ['b-dim', u.access_scope || 'public'];
    const [obCls, obTxt] = outMap[u.outbound_mode || 'direct'] || ['b-dim', u.outbound_mode || 'direct'];
    const interval = Number(u.min_interval_sec || 0);
    return `<div class="up-row">
      <div style="min-width:240px; flex:1;">
        <div class="row-flex" style="gap:6px;">
          <b>${escAttr(u.name || u.id)}</b>
          <span class="badge b-primary mono">${escAttr(u.prefix || '')}*</span>
          <span class="badge b-dim tnum">${mCount} 模型 · 并发 ${u.max_concurrency || 1}${interval > 0 ? ` · 冷却 ${interval}s` : ''}</span>
          <span class="badge ${scCls}">${scTxt}</span>
          <span class="badge ${obCls}">${obTxt}${u.outbound_mode === 'flclash' && u.flclash_group ? ' · ' + escAttr(u.flclash_group) : ''}</span>
        </div>
        <div class="muted mono" style="font-size:0.76rem; margin-top:3px;">${escAttr(u.base_url || '')}</div>
        ${u.protection_note ? `<div class="muted" style="font-size:0.74rem; margin-top:2px;display:flex;align-items:center;gap:2px;"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>${escAttr(u.protection_note)}</div>` : ''}
      </div>
      <div class="row-flex">
        <button type="button" role="switch" class="g-switch" aria-checked="${u.enabled ? 'true' : 'false'}"
          title="启停该独立上游" onclick="toggleUpstream('${escAttr(u.id)}', ${!u.enabled})"></button>
        <button class="btn btn-tonal btn-sm" onclick="refreshUpstream('${escAttr(u.id)}')">刷新模型</button>
        <button class="btn btn-ghost btn-sm" onclick="openUpstreamModal(window._UPSTREAMS[${idx}])">编辑</button>
        <button class="btn btn-red btn-sm" onclick="deleteUpstream('${escAttr(u.id)}')">删除</button>
      </div>
    </div>`;
  }).join('');
}
function syncUpstreamFormFields() {
  const scope = document.getElementById('upAccessScope').value;
  const outMode = document.getElementById('upOutboundMode').value;
  document.getElementById('upWhitelistWrap').classList.toggle('hidden', scope !== 'whitelist');
  document.getElementById('upFlclashGrpWrap').classList.toggle('hidden', outMode !== 'flclash');
  document.getElementById('upCustomProxyWrap').classList.toggle('hidden', outMode !== 'custom_proxy');
}
function applyClaudeOAuthPreset() {
  document.getElementById('upName').value = 'Claude Code OAuth';
  document.getElementById('upPrefix').value = 'claude-';
  document.getElementById('upMaxConc').value = '1';
  document.getElementById('upMinInterval').value = '15';
  document.getElementById('upAccessScope').value = 'admin_only';
  document.getElementById('upOutboundMode').value = 'flclash';
  document.getElementById('upProtectionNote').value = '单并发 + 15s 间隔冷却 + 固定纯净节点防跳 IP';
  syncUpstreamFormFields();
  toast('已填入 Claude Code OAuth 防封保护预设，请补充 Base URL、Token 与锁定策略组');
}
async function populateFcGroupDatalist() {
  const dl = document.getElementById('fcGroupsDatalist');
  if (!dl) return;
  let groups = (window._FL_STATE.data && window._FL_STATE.data.groups) || [];
  if (!groups.length) {
    try {
      const st = await api('/__zy/admin/mihomo/status');
      window._FL_STATE.data = st;
      groups = st.groups || [];
    } catch {}
  }
  dl.innerHTML = groups.map(g => `<option value="${escAttr(g.name)}">${escAttr(g.type || '')}</option>`).join('');
}
function openUpstreamModal(u = null) {
  document.getElementById('upId').value = u ? (u.id || '') : '';
  document.getElementById('upModalTitle').textContent = u ? '编辑独立上游' : '新增独立上游';
  document.getElementById('upName').value = u ? (u.name || '') : '';
  document.getElementById('upPrefix').value = u ? (u.prefix || '') : 'bonus-';
  document.getElementById('upBaseUrl').value = u ? (u.base_url || '') : '';
  document.getElementById('upApiKey').value = '';
  document.getElementById('upApiKey').placeholder = u ? '留空保持原 API Key / Token 不变' : 'sk-... 或 OAuth Token';
  document.getElementById('upMaxConc').value = u ? (u.max_concurrency ?? 1) : 1;
  document.getElementById('upMinInterval').value = u ? (u.min_interval_sec ?? 0) : 0;
  document.getElementById('upAccessScope').value = u ? (u.access_scope || 'public') : 'public';
  const wl = u && u.whitelist_discord_ids;
  document.getElementById('upWhitelistIds').value = Array.isArray(wl) ? wl.join(', ') : (wl || '');
  document.getElementById('upOutboundMode').value = u ? (u.outbound_mode || 'direct') : 'direct';
  document.getElementById('upFlclashGroup').value = u ? (u.flclash_group || '') : '';
  document.getElementById('upCustomProxyUrl').value = u ? (u.custom_proxy_url || '') : '';
  document.getElementById('upProtectionNote').value = u ? (u.protection_note || '') : '';
  syncUpstreamFormFields();
  populateFcGroupDatalist();
  openModal('modalUpstream');
}
async function saveUpstream() {
  const id = document.getElementById('upId').value.trim();
  const name = document.getElementById('upName').value.trim();
  const prefix = document.getElementById('upPrefix').value.trim();
  const base_url = document.getElementById('upBaseUrl').value.trim();
  const api_key = document.getElementById('upApiKey').value.trim();
  const max_concurrency = Math.max(1, Number(document.getElementById('upMaxConc').value || 1));
  const min_interval_sec = Math.max(0, Number(document.getElementById('upMinInterval').value || 0));
  const access_scope = document.getElementById('upAccessScope').value;
  const whitelist_discord_ids = document.getElementById('upWhitelistIds').value.split(/[\s,]+/).map(s => s.trim()).filter(Boolean);
  const outbound_mode = document.getElementById('upOutboundMode').value;
  const flclash_group = document.getElementById('upFlclashGroup').value.trim();
  const custom_proxy_url = document.getElementById('upCustomProxyUrl').value.trim();
  const protection_note = document.getElementById('upProtectionNote').value.trim();
  if (!prefix || !base_url) return toast('请填写模型前缀与 Base URL');
  const payload = {
    name: name || prefix, prefix, base_url, max_concurrency, min_interval_sec,
    access_scope, whitelist_discord_ids, outbound_mode, flclash_group, custom_proxy_url, protection_note,
  };
  if (api_key || !id) payload.api_key = api_key;
  try {
    const url = id ? `/__zy/admin/upstreams/${encodeURIComponent(id)}` : '/__zy/admin/upstreams';
    const r = await api(url, {
      method: id ? 'PUT' : 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    renderUpstreamsList(r.upstreams || []);
    closeModal('modalUpstream');
    toast(id ? '已更新独立上游' : '已添加独立上游');
  } catch (e) { toast(e.message); }
}
async function toggleUpstream(id, enabled) {
  try {
    const r = await api(`/__zy/admin/upstreams/${encodeURIComponent(id)}`, {
      method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ enabled })
    });
    renderUpstreamsList(r.upstreams || []);
  } catch (e) { toast(e.message); }
}
async function refreshUpstream(id) {
  toast('正在拉取该上游模型列表...');
  try {
    const r = await api(`/__zy/admin/upstreams/${encodeURIComponent(id)}/refresh`, { method: 'POST' });
    if (r.upstreams) renderUpstreamsList(r.upstreams);
    else loadModelsTab();
    toast(r.ok === false ? ('拉取失败: ' + (r.error || '')) : '已同步上游模型');
  } catch (e) { toast(e.message); }
}
async function deleteUpstream(id) {
  if (!confirm('确认删除该独立上游？')) return;
  try {
    const r = await api(`/__zy/admin/upstreams/${encodeURIComponent(id)}`, { method: 'DELETE' });
    renderUpstreamsList(r.upstreams || []);
    toast('已删除');
  } catch (e) { toast(e.message); }
}

function editBucket(b) {
  document.getElementById('bkId').value = b.id || '';
  document.getElementById('bkName').value = b.display_name || '';
  document.getElementById('bkMinClaim').value = b.min_claim ?? 10;
  document.getElementById('bkMaxClaim').value = b.max_claim ?? 30;
  document.getElementById('bkPoolOverride').value = b.daily_pool_override ?? -1;
  document.getElementById('bkLimit').value = b.default_daily_limit ?? 25;
  document.getElementById('bkPatterns').value = (b.match_patterns || []).join(', ');
  openModal('modalBucket');
}
async function saveBucket() {
  const id = document.getElementById('bkId').value.trim();
  const display_name = document.getElementById('bkName').value.trim() || id;
  const min_claim = Math.max(1, Number(document.getElementById('bkMinClaim').value || 10));
  const max_claim = Math.max(min_claim, Number(document.getElementById('bkMaxClaim').value || 30));
  const daily_pool_override = Number(document.getElementById('bkPoolOverride').value ?? -1);
  const default_daily_limit = Number(document.getElementById('bkLimit').value);
  const match_patterns = document.getElementById('bkPatterns').value.split(',').map(s => s.trim()).filter(Boolean);
  if (!id) return toast('请输入桶 ID');
  try {
    await api('/__zy/admin/buckets', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ id, display_name, min_claim, max_claim, daily_pool_override, default_daily_limit, match_patterns })
    });
    toast('已更新模型池 ' + id);
    closeModal('modalBucket');
    loadModelsTab();
  } catch (e) { toast(e.message); }
}

/* ==================== 4. BUILT-IN FLCLASH 5-MODULE WORKBENCH ==================== */
function flDelayBadge(ms) {
  const n = Number(ms || 0);
  if (n < 0) return '<span class="badge b-err">超时</span>';
  if (n === 0) return '<span class="badge b-dim">--</span>';
  const cls = n < 200 ? 'b-ok' : (n <= 500 ? 'b-warn' : 'b-err');
  return `<span class="badge ${cls} tnum">${n} ms</span>`;
}

function switchFcSubTab(sub) {
  window._FL_STATE.subTab = sub;
  document.querySelectorAll('.fc-subtab').forEach(b => b.classList.remove('active'));
  document.querySelectorAll('.fc-subpanel').forEach(p => p.classList.remove('active'));
  const btn = document.getElementById('fc-sub-' + sub);
  const pnl = document.getElementById('fc-panel-' + sub);
  if (btn) btn.classList.add('active');
  if (pnl) pnl.classList.add('active');
  refreshActiveFcSubTab();
}

function refreshActiveFcSubTab() {
  const sub = window._FL_STATE.subTab || 'dashboard';
  if (sub === 'dashboard' || sub === 'proxies') loadMihomoTab(false);
  else if (sub === 'profiles') loadFcProfiles();
  else if (sub === 'connections') loadFcConnections(false);
  else if (sub === 'logs') loadFcLogs(false);
}

function buildSmoothAreaPath(vals, w, h, maxVal, padTop) {
  if (!vals.length) return { line: '', area: '' };
  const pts = vals.map((v, i) => {
    const x = vals.length === 1 ? w : (i / (vals.length - 1)) * w;
    const y = h - (Math.min(maxVal, Math.max(0, v)) / maxVal) * (h - padTop);
    return [x, y];
  });
  let d = `M ${pts[0][0].toFixed(1)} ${pts[0][1].toFixed(1)}`;
  for (let i = 1; i < pts.length; i++) {
    const [x0, y0] = pts[i - 1];
    const [x1, y1] = pts[i];
    const cx = ((x0 + x1) / 2).toFixed(1);
    d += ` C ${cx} ${y0.toFixed(1)}, ${cx} ${y1.toFixed(1)}, ${x1.toFixed(1)} ${y1.toFixed(1)}`;
  }
  const area = `${d} L ${pts[pts.length - 1][0].toFixed(1)} ${h} L ${pts[0][0].toFixed(1)} ${h} Z`;
  return { line: d, area };
}

function fmtCoreVer(raw) {
  const ver = String(raw || '').trim().replace(/^v+/i, '');
  return ver ? 'v' + ver : '--';
}

function renderFcDashboard(d) {
  const tr = d.traffic || {};
  const sub = d.subscription || {};
  const mode = String(d.mode || 'rule').toLowerCase();

  const modeBadge = document.getElementById('fcHeaderModeBadge');
  if (modeBadge) modeBadge.textContent = mode.toUpperCase();

  const dot = document.getElementById('fcDashReachDot');
  dot.className = `dot-st ${d.reachable ? 'dot-ok' : 'dot-err'}`;
  dot.textContent = d.reachable ? '运行中' : '未启动';
  document.getElementById('fcDashVersion').textContent = fmtCoreVer(d.version || d.core_version);
  document.getElementById('fcDashPort').textContent = d.proxy_url || '--';
  document.getElementById('fcDashProfile').textContent = sub.profile_title || '未激活配置';

  document.getElementById('fcDashDown').textContent = `↓ ${fmtSpeed(tr.down_bps || 0)}`;
  document.getElementById('fcDashUp').textContent = `↑ ${fmtSpeed(tr.up_bps || 0)}`;
  document.getElementById('fcDashTotals').textContent = `累计 ↓ ${fmtBytes(tr.down_total || 0)} / ↑ ${fmtBytes(tr.up_total || 0)}`;
  document.getElementById('fcDashMem').textContent = fmtBytes(tr.memory_bytes || 0);
  document.getElementById('fcDashConnCnt').textContent = `${tr.active_connections || 0} 条活跃连接`;

  const pGrpName = d.primary_group || (d.groups && d.groups[0] && d.groups[0].name) || '--';
  const pGrp = (d.groups || []).find(g => g.name === pGrpName) || (d.groups || [])[0] || null;
  document.getElementById('fcDashPrimaryGrp').textContent = pGrpName;
  const landing = (pGrp && (pGrp.resolved_leaf || pGrp.now)) || d.auto_resolved_node || d.active_node || '--';
  const landingDelay = pGrp ? pGrp.resolved_delay_ms : 0;
  document.getElementById('fcDashLandingNode').textContent = landing;
  document.getElementById('fcDashLandingSub').textContent = pGrp
    ? `当前选择：${pGrp.now || '--'}${pGrp.resolved_leaf && pGrp.resolved_leaf !== pGrp.now ? ' → ' + pGrp.resolved_leaf : ''} (${pGrp.type || ''})`
    : '等待内核同步策略组';
  document.getElementById('fcDashLandingDelay').innerHTML = flDelayBadge(landingDelay);

  // Dual-area smooth speed waveform SVG
  const hist = (d.speed_history && d.speed_history.length) ? d.speed_history : [{ down_bps: 0, up_bps: 0, memory_bytes: 0 }, { down_bps: 0, up_bps: 0, memory_bytes: 0 }];
  const downs = hist.map(x => Number(x.down_bps || 0));
  const ups = hist.map(x => Number(x.up_bps || 0));
  const maxSpd = Math.max(1024, ...downs, ...ups);
  const wDown = buildSmoothAreaPath(downs, 600, 112, maxSpd, 14);
  const wUp = buildSmoothAreaPath(ups, 600, 112, maxSpd, 14);
  document.getElementById('fcSpeedWaveBox').innerHTML = `
    <svg class="fc-wave-svg" viewBox="0 0 600 112" preserveAspectRatio="none">
      <defs>
        <linearGradient id="fcGradDown" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="var(--primary)" stop-opacity="0.35"/>
          <stop offset="100%" stop-color="var(--primary)" stop-opacity="0.02"/>
        </linearGradient>
        <linearGradient id="fcGradUp" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="var(--info)" stop-opacity="0.28"/>
          <stop offset="100%" stop-color="var(--info)" stop-opacity="0.02"/>
        </linearGradient>
      </defs>
      <path d="${wDown.area}" fill="url(#fcGradDown)"/>
      <path d="${wDown.line}" fill="none" stroke="var(--primary)" stroke-width="2.2"/>
      <path d="${wUp.area}" fill="url(#fcGradUp)"/>
      <path d="${wUp.line}" fill="none" stroke="var(--info)" stroke-width="1.8"/>
    </svg>`;

  // Memory sparkline SVG
  const mems = hist.map(x => Number(x.memory_bytes || 0));
  const maxMem = Math.max(1024 * 1024, ...mems);
  const wMem = buildSmoothAreaPath(mems, 180, 42, maxMem, 6);
  document.getElementById('fcMemSparkBox').innerHTML = `
    <svg viewBox="0 0 180 42" style="width:100%;height:100%;display:block;" preserveAspectRatio="none">
      <path d="${wMem.area}" fill="var(--primary-soft)"/>
      <path d="${wMem.line}" fill="none" stroke="var(--primary)" stroke-width="1.8"/>
    </svg>`;
}

async function setFcOutboundMode(mode) {
  try {
    const r = await api('/__zy/admin/mihomo/mode', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ mode })
    });
    toast(r.message || `已切换为 ${mode}`);
    loadMihomoTab(false);
  } catch (e) { toast(e.message); }
}

function maskIpStr(ip) {
  if (!ip) return '--';
  if (!window._FL_STATE.maskIp) return ip;
  if (ip.includes('.')) {
    const p = ip.split('.');
    return p.length === 4 ? `${p[0]}.${p[1]}.*.*` : ip;
  }
  return ip.slice(0, 10) + '::****';
}

/* --- FlClash 服务状态 (Service Status): dashboard card (5 core links) --- */
const FC_SVC_DEFS = [
  { id: 'gemini', label: 'Gemini' }, { id: 'claude', label: 'Claude' }, { id: 'chatgpt', label: 'ChatGPT' },
  { id: 'discord', label: 'Discord' }, { id: 'google', label: 'Google' },
];
const FC_SVC_ICONS = {
  'google': '<path d="M20 11.2h-8v3.2h4.6a4.9 4.9 0 1 1-1.5-5.3l2.3-2.3A8.1 8.1 0 1 0 20.1 12c0-.3 0-.5-.1-.8z"/>',
  'chatgpt': '<path d="M12 3l7.8 4.5v9L12 21l-7.8-4.5v-9z"/><path d="M12 8l3.5 2v4L12 16l-3.5-2v-4z"/>',
  'claude': '<path d="M12 3v18M3 12h18M5.6 5.6l12.8 12.8M18.4 5.6 5.6 18.4"/>',
  'gemini': '<path d="M12 2.5c.6 5.1 4.4 8.9 9.5 9.5-5.1.6-8.9 4.4-9.5 9.5-.6-5.1-4.4-8.9-9.5-9.5 5.1-.6 8.9-4.4 9.5-9.5z"/>',
  'discord': '<path d="M8.5 7.6a13 13 0 0 1 7 0M8.5 16.6c2.3.7 4.7.7 7 0"/><path d="M7.4 7.8 5 8.6C3.5 11.3 2.8 14 3 17c1.4 1.1 2.9 1.8 4.5 2.2l1-1.8M16.6 7.8l2.4.8c1.5 2.7 2.2 5.4 2 8.4-1.4 1.1-2.9 1.8-4.5 2.2l-1-1.8"/><circle cx="9.5" cy="13" r="1"/><circle cx="14.5" cy="13" r="1"/>',
};
const FC_SVC_UI = {
  close: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>',
  back: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m15 18-6-6 6-6"/></svg>',
  bolt: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M13 2 4 14h7l-1 8 9-12h-7z"/></svg>',
  sliders: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/></svg>',
  up: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m18 15-6-6-6 6"/></svg>',
  down: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>',
};
window._FC_SVC = { items: {}, probing: new Set(), probingAll: false, manage: false, note: '', noteWarn: false, loaded: false, loading: false };

function fcSvcIds() { return FC_SVC_DEFS.map(d => d.id); }
function fcSvcDef(id) { return FC_SVC_DEFS.find(d => d.id === id) || { id, label: id }; }
function fcSvcCfg() {
  const ids = fcSvcIds();
  try {
    const c = JSON.parse(localStorage.getItem('zy_fc_services_cfg') || 'null');
    if (c && Array.isArray(c.order)) {
      const order = c.order.filter(id => ids.includes(id));
      ids.forEach(id => { if (!order.includes(id)) order.push(id); });
      const disabled = (Array.isArray(c.disabled) ? c.disabled : []).filter(id => ids.includes(id));
      return { order, disabled };
    }
  } catch (e) {}
  return { order: ids.slice(), disabled: [] };
}
function fcSvcSaveCfg(cfg) {
  try { localStorage.setItem('zy_fc_services_cfg', JSON.stringify({ order: cfg.order, disabled: cfg.disabled })); } catch (e) {}
}
function fcSvcEnabledIds() {
  const cfg = fcSvcCfg();
  return cfg.order.filter(id => !cfg.disabled.includes(id));
}
function fcSvcMerge(list) {
  (Array.isArray(list) ? list : []).forEach(sv => {
    if (sv && sv.id) window._FC_SVC.items[sv.id] = Object.assign({}, window._FC_SVC.items[sv.id] || {}, sv);
  });
}
function fcSvcSetNote(msg, warn) { window._FC_SVC.note = msg || ''; window._FC_SVC.noteWarn = Boolean(warn); }

async function loadFcServices() {
  const S = window._FC_SVC;
  if (S.loading) return;
  S.loading = true;
  try {
    const r = await api('/__zy/admin/mihomo/services');
    fcSvcMerge(r && r.services);
    fcSvcSetNote('', false);
  } catch (e) {
    fcSvcSetNote('服务状态接口暂未就绪，已显示默认 5 项核心链路（待检测）。后端上线后点击闪电按钮即可检测。', true);
  } finally {
    S.loading = false;
    S.loaded = true;
    renderFcServices();
  }
}

async function probeFcServices(targets) {
  const S = window._FC_SVC;
  const single = Array.isArray(targets) && targets.length > 0;
  const ids = single ? targets.filter(id => fcSvcIds().includes(id)) : fcSvcEnabledIds();
  if (!ids.length) { toast('请先在「管理服务项」中启用至少一项服务'); return; }
  if (!single) { if (S.probingAll) return; S.probingAll = true; }
  else if (ids.every(id => S.probing.has(id))) return;
  ids.forEach(id => S.probing.add(id));
  renderFcServices();
  try {
    let r;
    try {
      r = await api('/__zy/admin/mihomo/services/probe', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ targets: ids })
      });
    } catch (e404) {
      if (e404 && String(e404.message || '').includes('404')) {
        r = await api('/__zy/admin/mihomo/probe-targets', { method: 'POST' });
      } else {
        throw e404;
      }
    }
    fcSvcMerge(r && (r.services || r.targets));
    fcSvcSetNote('', false);
  } catch (e) {
    fcSvcSetNote('服务探测暂不可用：' + (e && e.message ? e.message : '未知错误'), true);
  } finally {
    ids.forEach(id => S.probing.delete(id));
    if (!single) S.probingAll = false;
    renderFcServices();
  }
}

function fcSvcToggleManage() {
  window._FC_SVC.manage = !window._FC_SVC.manage;
  renderFcServices();
}
function fcSvcMove(id, dir) {
  const cfg = fcSvcCfg();
  const i = cfg.order.indexOf(id);
  const j = i + (dir < 0 ? -1 : 1);
  if (i < 0 || j < 0 || j >= cfg.order.length) return;
  const tmp = cfg.order[i]; cfg.order[i] = cfg.order[j]; cfg.order[j] = tmp;
  fcSvcSaveCfg(cfg);
  renderFcServices();
}
function fcSvcToggleEnabled(id) {
  const cfg = fcSvcCfg();
  if (cfg.disabled.includes(id)) cfg.disabled = cfg.disabled.filter(x => x !== id);
  else cfg.disabled.push(id);
  fcSvcSaveCfg(cfg);
  renderFcServices();
}

function fcSvcLogo(id, status) {
  return `<span class="fc-svc-logo"><svg viewBox="0 0 24 24" aria-hidden="true">${FC_SVC_ICONS[id] || '<circle cx="12" cy="12" r="8"/>'}</svg>${status ? `<span class="fc-svc-dot ${escAttr(status)}"></span>` : ''}</span>`;
}
function fcSvcDelayHtml(id, sv) {
  if (window._FC_SVC.probing.has(id)) return '<span class="fc-svc-delay"><span class="fc-svc-spin" aria-label="检测中"></span></span>';
  const st = sv.status || 'pending';
  if (st === 'pending') return '<span class="fc-svc-delay pending">待检测</span>';
  if (st === 'timeout') return '<span class="fc-svc-delay err">超时</span>';
  if (st === 'failed') return '<span class="fc-svc-delay err">失败</span>';
  if (st === 'restricted') return '<span class="fc-svc-delay warn">受限</span>';
  const d = Number(sv.delay_ms);
  return `<span class="fc-svc-delay">${Number.isFinite(d) && sv.delay_ms != null ? Math.round(d) + ' ms' : '—'}</span>`;
}
function fcSvcListHtml() {
  const S = window._FC_SVC;
  const ids = fcSvcEnabledIds();
  if (!ids.length) return '<div class="fc-svc-note">所有服务项均已停用，点击右上角调节按钮启用需要检测的服务。</div>';
  return `<div class="fc-svc-list">${ids.map(id => {
    const def = fcSvcDef(id);
    const sv = S.items[id] || {};
    const st = sv.status || 'pending';
    const region = String(sv.region || '').trim().toUpperCase();
    const ip = String(sv.ip || '').trim();
    const sub = (region || ip)
      ? `${region ? `<span class="fc-svc-region">${escAttr(region)}</span>` : ''}${ip ? `<span class="fc-svc-ip" title="${escAttr(ip)}">${escAttr(ip)}</span>` : ''}`
      : '<span>—</span>';
    const tip = `点击重新检测 ${def.label}${sv.node ? ' · 出口节点 ' + sv.node : ''}`;
    return `<button type="button" class="fc-svc-row" title="${escAttr(tip)}" onclick="probeFcServices(['${id}'])">
      ${fcSvcLogo(id, st)}
      <span class="fc-svc-mid"><span class="fc-svc-name">${escAttr(def.label)}</span><span class="fc-svc-sub">${sub}</span></span>
      ${fcSvcDelayHtml(id, sv)}
    </button>`;
  }).join('')}</div>`;
}
function fcSvcManageHtml() {
  const cfg = fcSvcCfg();
  const n = cfg.order.length;
  return `<div class="fc-svc-list">${cfg.order.map((id, i) => {
    const on = !cfg.disabled.includes(id);
    return `<div class="fc-svc-row mrow${on ? '' : ' off'}">
      ${fcSvcLogo(id, '')}
      <span class="fc-svc-mid"><span class="fc-svc-name">${escAttr(fcSvcDef(id).label)}</span></span>
      <span class="fc-svc-mbtns">
        <button type="button" class="fc-svc-iconbtn" title="上移" aria-label="上移" ${i === 0 ? 'disabled' : ''} onclick="fcSvcMove('${id}', -1)">${FC_SVC_UI.up}</button>
        <button type="button" class="fc-svc-iconbtn" title="下移" aria-label="下移" ${i === n - 1 ? 'disabled' : ''} onclick="fcSvcMove('${id}', 1)">${FC_SVC_UI.down}</button>
        <button type="button" class="g-switch" role="switch" aria-checked="${on}" aria-label="启用 ${escAttr(fcSvcDef(id).label)}" onclick="fcSvcToggleEnabled('${id}')"></button>
      </span>
    </div>`;
  }).join('')}</div><div class="fc-svc-note">启用状态与排序保存在本机浏览器，仅影响服务状态列表与一键检测范围。</div>`;
}
function fcSvcComponentHtml(inSheet) {
  const S = window._FC_SVC;
  let lead = '';
  if (S.manage) lead = `<button type="button" class="fc-svc-iconbtn" title="返回" aria-label="返回" onclick="fcSvcToggleManage()">${FC_SVC_UI.back}</button>`;
  const head = `<div class="fc-svc-head">
    <span class="fc-svc-title">${lead}<span>${S.manage ? '管理服务项' : '服务状态'}</span></span>
    <span class="fc-svc-actions">
      <button type="button" class="fc-svc-iconbtn${S.probingAll ? ' spinning' : ''}" title="并发检测全部已启用服务" aria-label="并发检测全部已启用服务" ${S.probingAll ? 'disabled' : ''} onclick="probeFcServices()">${FC_SVC_UI.bolt}</button>
      <button type="button" class="fc-svc-iconbtn${S.manage ? ' on' : ''}" title="管理服务项" aria-label="管理服务项" aria-pressed="${S.manage}" onclick="fcSvcToggleManage()">${FC_SVC_UI.sliders}</button>
    </span>
  </div>`;
  const note = (!S.manage && S.note) ? `<div class="fc-svc-note${S.noteWarn ? ' warn' : ''}">${escAttr(S.note)}</div>` : '';
  return `<div class="fc-svc">${head}${note}${S.manage ? fcSvcManageHtml() : fcSvcListHtml()}</div>`;
}
function renderFcServices() {
  const dash = document.getElementById('fcSvcDash');
  if (dash) dash.innerHTML = fcSvcComponentHtml(false);
}

function setFcProxySort(mode) {
  window._FL_STATE.proxySort = mode === 'delay' ? 'delay' : 'default';
  const a = document.getElementById('fcSortDefaultBtn');
  const b = document.getElementById('fcSortDelayBtn');
  if (a) a.classList.toggle('active', window._FL_STATE.proxySort === 'default');
  if (b) b.classList.toggle('active', window._FL_STATE.proxySort === 'delay');
  renderFcProxies();
}

/* --- 4.2 Proxies: True FlClash 2-Column Independent Accordion & Tab Mode --- */
function setFcProxyViewMode(mode) {
  window._FL_STATE.proxyViewMode = mode === 'tab' ? 'tab' : 'list';
  document.getElementById('fcViewListBtn').classList.toggle('active', window._FL_STATE.proxyViewMode === 'list');
  document.getElementById('fcViewTabBtn').classList.toggle('active', window._FL_STATE.proxyViewMode === 'tab');
  const toggleBtn = document.getElementById('fcToggleAllAccBtn');
  if (toggleBtn) toggleBtn.classList.toggle('hidden', window._FL_STATE.proxyViewMode === 'tab');
  renderFcProxies();
}
function selectFcGroupTab(name) {
  window._FL_STATE.activeGroup = name;
  renderFcProxies();
}
function toggleFcGroupAccordion(name) {
  const s = window._FL_STATE.expandedGroups;
  if (s.has(name)) s.delete(name);
  else s.add(name);
  renderFcProxies();
}
function toggleFcAllAccordions() {
  const groups = (window._FL_STATE.data && window._FL_STATE.data.groups) || [];
  const s = window._FL_STATE.expandedGroups;
  const allOpen = groups.length > 0 && groups.every(g => s.has(g.name));
  if (allOpen) s.clear();
  else groups.forEach(g => s.add(g.name));
  renderFcProxies();
}
function toggleFcHideTimeout() {
  window._FL_STATE.hideTimeout = !window._FL_STATE.hideTimeout;
  const b = document.getElementById('fcHideTimeoutBtn');
  b.textContent = window._FL_STATE.hideTimeout ? '隐藏超时：开' : '隐藏超时：关';
  b.className = window._FL_STATE.hideTimeout ? 'btn btn-tonal btn-sm' : 'btn btn-ghost btn-sm';
  renderFcProxies();
}
function locateFcSelectedNode(groupName = null) {
  let el = null;
  if (groupName) {
    const cards = Array.from(document.querySelectorAll('#fcProxiesContainer .fc-node.selected'));
    el = cards.find(c => c.dataset.grp === groupName) || null;
  } else {
    el = document.querySelector('#fcProxiesContainer .fc-node.selected');
  }
  if (!el) return toast('当前组未找到已选中节点');
  el.scrollIntoView({ behavior: 'smooth', block: 'center' });
  el.classList.add('flash-loc');
  setTimeout(() => el.classList.remove('flash-loc'), 1200);
}
function fcGroupMonogram(name) {
  const clean = String(name || '?').replace(/^[\s\W_]+/, '').trim() || String(name || '?');
  return clean.slice(0, 1).toUpperCase();
}
function fcFilterAndSortCandidates(grp, kw) {
  const sortMode = window._FL_STATE.proxySort || 'default';
  let cands = [...(grp.candidates || [])];
  if (kw && !String(grp.name || '').toLowerCase().includes(kw)) {
    cands = cands.filter(c =>
      String(c.name || '').toLowerCase().includes(kw) ||
      String(c.type || '').toLowerCase().includes(kw)
    );
  }
  if (window._FL_STATE.hideTimeout) {
    cands = cands.filter(c => Number(c.delay_ms || 0) >= 0);
  }
  if (sortMode === 'delay') {
    cands.sort((a, b) => (a.delay_ms > 0 ? a.delay_ms : 999999) - (b.delay_ms > 0 ? b.delay_ms : 999999));
  } else if (sortMode === 'name') {
    cands.sort((a, b) => String(a.name || '').localeCompare(String(b.name || '')));
  }
  return cands;
}
function renderFcNodeTileHtml(grp, c) {
  const selectable = Boolean(grp.selectable);
  const isSel = Boolean(c.selected || c.name === grp.now);
  const proto = String(c.type || 'PROXY').toUpperCase();
  const clickAttr = selectable
    ? `onclick="selectFcGroupNode(this.dataset.grp, this.dataset.node)"`
    : `onclick="toast('该组为自动测速/故障转移策略组，由内核自动择优')"`;
  return `<div class="fc-node ${isSel ? 'selected' : ''} ${selectable ? '' : 'readonly'}" data-grp="${escAttr(grp.name)}" data-node="${escAttr(c.name)}" ${clickAttr}>
    <div class="fc-node-top">
      <span class="fc-node-name" title="${escAttr(c.name)}">${escAttr(c.name)}</span>
      <button type="button" class="fc-ping-btn" data-node="${escAttr(c.name)}" title="单点测速"
        onclick="event.stopPropagation(); testSingleNode(this.dataset.node, this)">
        <svg viewBox="0 0 24 24"><path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"/></svg>
      </button>
    </div>
    ${c.resolved_now ? `<div class="fc-node-res" title="${escAttr(c.resolved_now)}">→ ${escAttr(c.resolved_now)}</div>` : ''}
    <div class="fc-node-bot">
      <div class="row-flex" style="gap:4px;">
        <span class="badge b-dim mono" style="font-size:0.68rem;">${escAttr(proto)}</span>
        ${c.udp ? '<span class="badge b-info mono" style="font-size:0.66rem;">UDP</span>' : ''}
      </div>
      ${flDelayBadge(c.delay_ms)}
    </div>
  </div>`;
}
function renderFcAccordionCard(grp, kw) {
  const isOpen = Boolean(kw) || window._FL_STATE.expandedGroups.has(grp.name);
  const mono = fcGroupMonogram(grp.name);
  const iconHtml = grp.icon
    ? `<img src="${escAttr(grp.icon)}" alt="" onerror="this.remove();this.parentNode.textContent='${escAttr(mono)}'" />`
    : escAttr(mono);
  const subTxt = (grp.resolved_leaf && grp.resolved_leaf !== grp.now)
    ? `${grp.now || '--'} · ${grp.resolved_leaf}`
    : (grp.now || '--');
  const rightHtml = isOpen
    ? `<button type="button" class="fc-circle-btn" data-grp="${escAttr(grp.name)}" title="定位当前选中节点" onclick="event.stopPropagation(); locateFcSelectedNode(this.dataset.grp)">
         <svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="7"/><circle cx="12" cy="12" r="2"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/></svg>
       </button>
       <button type="button" class="fc-circle-btn" data-grp="${escAttr(grp.name)}" title="本组并发测速" onclick="event.stopPropagation(); testFcGroupDelay(this.dataset.grp, this)">
         <svg viewBox="0 0 24 24"><path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"/></svg>
       </button>
       <span class="fc-circle-btn" aria-hidden="true"><svg class="fc-acc-chevron" viewBox="0 0 24 24"><polyline points="9 18 15 12 9 6"/></svg></span>`
    : `<span class="fc-acc-type">${escAttr(grp.type || 'Group')}</span>
       <span class="fc-circle-btn" aria-hidden="true"><svg class="fc-acc-chevron" viewBox="0 0 24 24"><polyline points="9 18 15 12 9 6"/></svg></span>`;

  let bodyHtml = '';
  if (isOpen) {
    const cands = fcFilterAndSortCandidates(grp, kw);
    const nodesHtml = cands.length
      ? cands.map(c => renderFcNodeTileHtml(grp, c)).join('')
      : '<div class="muted tc" style="grid-column:1/-1;padding:14px;">该策略组暂无匹配节点</div>';
    bodyHtml = `<div class="fc-acc-body"><div class="fc-acc-nodes">${nodesHtml}</div></div>`;
  }
  return `<div class="fc-acc-card ${isOpen ? 'expanded' : ''}">
    <div class="fc-acc-head" data-grp="${escAttr(grp.name)}" onclick="toggleFcGroupAccordion(this.dataset.grp)">
      <div class="fc-acc-left">
        <div class="fc-acc-icon">${iconHtml}</div>
        <div class="fc-acc-meta">
          <div class="fc-acc-title" title="${escAttr(grp.name)}">${escAttr(grp.name)}</div>
          <div class="fc-acc-sub" title="${escAttr(subTxt)}">${escAttr(subTxt)}</div>
        </div>
      </div>
      <div class="fc-acc-right">${rightHtml}</div>
    </div>
    ${bodyHtml}
  </div>`;
}

function renderFcProxies() {
  const d = window._FL_STATE.data;
  const bar = document.getElementById('fcGroupBar');
  const box = document.getElementById('fcProxiesContainer');
  if (!d) return;
  const groups = d.groups || [];
  if (!groups.length) {
    bar.classList.add('hidden');
    bar.innerHTML = '';
    box.innerHTML = '<div class="card"><div class="muted tc" style="padding:26px;">尚未加载策略组，请先在「配置」模块导入远程订阅或本地 YAML。</div></div>';
    return;
  }

  const kw = (document.getElementById('fcProxySearch')?.value || '').trim().toLowerCase();
  const mode = window._FL_STATE.proxyViewMode || 'list';

  // Update Expand/Collapse All button text
  const toggleBtn = document.getElementById('fcToggleAllAccBtn');
  if (toggleBtn) {
    const allOpen = groups.every(g => window._FL_STATE.expandedGroups.has(g.name));
    toggleBtn.textContent = allOpen ? '全部收起' : '全部展开';
    toggleBtn.classList.toggle('hidden', mode === 'tab');
  }

  if (mode === 'list') {
    bar.classList.add('hidden');
    const matchedGroups = kw
      ? groups.filter(g =>
          String(g.name || '').toLowerCase().includes(kw) ||
          (g.candidates || []).some(c =>
            String(c.name || '').toLowerCase().includes(kw) ||
            String(c.type || '').toLowerCase().includes(kw)
          )
        )
      : groups;
    if (!matchedGroups.length) {
      box.innerHTML = '<div class="card"><div class="muted tc" style="padding:22px;">未找到匹配的策略组或节点</div></div>';
      return;
    }
    const leftHtml = [];
    const rightHtml = [];
    matchedGroups.forEach((g, idx) => {
      const card = renderFcAccordionCard(g, kw);
      if (idx % 2 === 0) leftHtml.push(card);
      else rightHtml.push(card);
    });
    box.innerHTML = `<div class="fc-group-cols">
      <div class="fc-group-col">${leftHtml.join('')}</div>
      <div class="fc-group-col">${rightHtml.join('')}</div>
    </div>`;
    return;
  }

  // Tab View Mode
  bar.classList.remove('hidden');
  if (!window._FL_STATE.activeGroup || !groups.some(g => g.name === window._FL_STATE.activeGroup)) {
    window._FL_STATE.activeGroup = d.primary_group || groups[0].name;
  }
  bar.innerHTML = groups.map(g => {
    const act = g.name === window._FL_STATE.activeGroup;
    return `<button type="button" class="fc-group-pill ${act ? 'active' : ''}" data-grp="${escAttr(g.name)}" onclick="selectFcGroupTab(this.dataset.grp)">
      <span>${escAttr(g.name)}</span>
      <span class="badge b-dim mono" style="font-size:0.67rem;">${escAttr(g.type || '')}</span>
      <span class="muted" style="font-size:0.72rem;max-width:110px;overflow:hidden;text-overflow:ellipsis;">${escAttr(g.now || '')}</span>
    </button>`;
  }).join('');

  const cur = groups.find(g => g.name === window._FL_STATE.activeGroup) || groups[0];
  const cands = fcFilterAndSortCandidates(cur, kw);
  const nodesHtml = cands.length
    ? cands.map(c => renderFcNodeTileHtml(cur, c)).join('')
    : '<div class="muted tc" style="grid-column:1/-1;padding:18px;">该策略组暂无匹配节点</div>';
  box.innerHTML = `<div class="card">
    <div class="row-flex" style="justify-content:space-between;margin-bottom:12px;">
      <div class="row-flex">
        <b>${escAttr(cur.name)}</b>
        <span class="badge b-dim mono">${escAttr(cur.type || 'Group')}</span>
        <span class="badge b-primary">${escAttr(cur.now || '--')}</span>
      </div>
      <div class="row-flex">
        <button class="btn btn-ghost btn-sm" type="button" onclick="locateFcSelectedNode('${escAttr(cur.name)}')"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1"/></svg>定位选中</button>
        <button class="btn btn-primary btn-sm" type="button" onclick="testFcGroupDelay('${escAttr(cur.name)}', this)"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M13 2 4 14h7l-1 8 9-12h-7z"/></svg>组内并发测速</button>
      </div>
    </div>
    <div class="fc-node-grid">${nodesHtml}</div>
  </div>`;
}

/* ---- delay map helpers: resolve sub-group leaves, backfill every group/candidate ---- */
function fcGroupMap(st) {
  const m = new Map();
  ((st && st.groups) || []).forEach(g => { if (g && g.name) m.set(g.name, g); });
  return m;
}
function fcResolveLeaf(name, gm, visited) {
  let cur = name;
  const seen = visited || new Set();
  while (cur && gm.has(cur) && !seen.has(cur)) {
    seen.add(cur);
    const g = gm.get(cur);
    if (!g.now || g.now === cur) break;
    cur = g.now;
  }
  return cur;
}
function fcRefreshResolved(st, extraDelays) {
  if (!st || !Array.isArray(st.groups)) return;
  const gm = fcGroupMap(st);
  const leafDelay = new Map();
  st.groups.forEach(g => (g.candidates || []).forEach(c => {
    if (gm.has(c.name) || c.delay_ms == null) return;
    const v = Number(c.delay_ms);
    if (!leafDelay.has(c.name) || v > 0) leafDelay.set(c.name, v);
  }));
  if (extraDelays) Object.keys(extraDelays).forEach(k => { if (!gm.has(k)) leafDelay.set(k, Number(extraDelays[k])); });
  st.groups.forEach(g => {
    const leaf = fcResolveLeaf(g.now, gm, new Set([g.name]));
    g.resolved_leaf = leaf || g.now || '';
    if (leafDelay.has(g.resolved_leaf)) g.resolved_delay_ms = leafDelay.get(g.resolved_leaf);
    (g.candidates || []).forEach(c => {
      c.selected = c.name === g.now;
      if (gm.has(c.name)) {
        c.is_group = true;
        const lf = fcResolveLeaf(c.name, gm, new Set());
        c.resolved_now = lf && lf !== c.name ? lf : '';
      }
    });
  });
}
function applyFcDelaysMap(delays) {
  const st = window._FL_STATE.data;
  if (!st || !Array.isArray(st.groups) || !delays || typeof delays !== 'object') return 0;
  const has = k => Object.prototype.hasOwnProperty.call(delays, k);
  const gm = fcGroupMap(st);
  let touched = 0;
  st.groups.forEach(g => (g.candidates || []).forEach(c => {
    if (has(c.name)) {
      c.delay_ms = Number(delays[c.name]);
      c.alive = c.delay_ms > 0;
      touched++;
    }
  }));
  // sub-group candidates inherit the delay of their currently resolved leaf when the direct value is missing / timed out
  st.groups.forEach(g => (g.candidates || []).forEach(c => {
    if (!(c.is_group || gm.has(c.name))) return;
    const leaf = fcResolveLeaf(c.name, gm, new Set());
    if (!leaf || leaf === c.name || !has(leaf)) return;
    const leafV = Number(delays[leaf]);
    const directV = has(c.name) ? Number(delays[c.name]) : NaN;
    if (!(directV > 0) && leafV > 0) { c.delay_ms = leafV; c.alive = true; touched++; }
  }));
  fcRefreshResolved(st, delays);
  return touched;
}
function fcRerender() {
  const st = window._FL_STATE.data;
  renderFcProxies();
  if (st) renderFcDashboard(st);
}
function fcBtnBusy(btn, on) {
  if (!btn) return;
  const iconOnly = btn.classList.contains('fc-circle-btn') || btn.classList.contains('fc-ping-btn');
  if (on) {
    btn.disabled = true;
    btn.classList.add('is-busy');
    if (!iconOnly) { btn.dataset.fcLabel = btn.innerHTML; btn.textContent = '测速中...'; }
  } else {
    btn.disabled = false;
    btn.classList.remove('is-busy');
    if (btn.dataset.fcLabel != null) { btn.innerHTML = btn.dataset.fcLabel; delete btn.dataset.fcLabel; }
  }
}
function fcDelaySummary(delays) {
  const names = Object.keys(delays || {});
  const ok = names.filter(k => Number(delays[k]) > 0).length;
  return { total: names.length, ok };
}
const FC_TESTING = new Set();

async function selectFcGroupNode(group, name) {
  const st = window._FL_STATE.data;
  const g = st && (st.groups || []).find(x => x.name === group);
  let snapshot = null;
  if (g) {
    snapshot = JSON.stringify(st.groups);
    g.now = name;
    fcRefreshResolved(st);
    fcRerender();
  }
  try {
    const r = await api('/__zy/admin/mihomo/select', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ group, name })
    });
    const cur = window._FL_STATE.data;
    if (cur && r && Array.isArray(r.groups) && r.groups.length) { cur.groups = r.groups; fcRefreshResolved(cur); }
    if (r && r.delays) applyFcDelaysMap(r.delays);
    if (r && (r.groups || r.delays)) fcRerender();
    toast((r && r.message) || `已将 ${group} 切换至 ${name}`);
  } catch (e) {
    if (snapshot && window._FL_STATE.data === st) {
      st.groups = JSON.parse(snapshot);
      fcRerender();
    }
    toast(e.message);
  }
}

async function testFcGroupDelay(groupOverride = null, btnEl = null) {
  const grp = groupOverride || window._FL_STATE.activeGroup || null;
  const key = 'group:' + (grp || '*');
  if (FC_TESTING.has(key)) return;
  FC_TESTING.add(key);
  fcBtnBusy(btnEl, true);
  toast(`正在并发测速${grp ? ' [' + grp + ']' : ''}...`);
  try {
    const r = await api('/__zy/admin/mihomo/test-delay', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ group: grp, test_url: 'google' })
    });
    const delays = (r && r.delays && typeof r.delays === 'object') ? r.delays : {};
    applyFcDelaysMap(delays);
    fcRerender();
    const sm = fcDelaySummary(delays);
    toast(sm.total ? `${grp ? grp + ' ' : ''}测速完成：${sm.ok} / ${sm.total} 个节点可用` : '测速完成');
  } catch (e) { toast(e.message); }
  finally { FC_TESTING.delete(key); fcBtnBusy(btnEl, false); }
}

async function testFcAllDelay() {
  if (FC_TESTING.has('all')) return;
  FC_TESTING.add('all');
  const btn = document.getElementById('fcAllDelayBtn');
  fcBtnBusy(btn, true);
  toast('正在对全部节点并发测速...');
  try {
    const r = await api('/__zy/admin/mihomo/test-delay', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}'
    });
    const delays = (r && r.delays && typeof r.delays === 'object') ? r.delays : {};
    applyFcDelaysMap(delays);
    fcRerender();
    const sm = fcDelaySummary(delays);
    toast(sm.total ? `总代理测速完成：${sm.ok} / ${sm.total} 个节点可用` : '总代理测速完成');
  } catch (e) { toast(e.message); }
  finally { FC_TESTING.delete('all'); fcBtnBusy(btn, false); }
}

async function testSingleNode(name, btnEl = null) {
  const key = 'node:' + name;
  if (FC_TESTING.has(key)) return;
  FC_TESTING.add(key);
  fcBtnBusy(btnEl, true);
  try {
    const r = await api('/__zy/admin/mihomo/test-delay', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ nodes: [name], test_url: 'google' })
    });
    const delays = (r && r.delays && typeof r.delays === 'object') ? r.delays : {};
    applyFcDelaysMap(delays);
    fcRerender();
    const v = Object.prototype.hasOwnProperty.call(delays, name) ? Number(delays[name]) : NaN;
    toast(Number.isFinite(v) ? (v > 0 ? `${name}：${Math.round(v)} ms` : `${name}：超时`) : `${name} 测速完成`);
  } catch (e) { toast(e.message); }
  finally { FC_TESTING.delete(key); fcBtnBusy(btnEl, false); }
}

/* --- 4.3 Profiles Repository --- */
async function loadFcProfiles() {
  try {
    const d = await api('/__zy/admin/mihomo/profiles');
    window._FL_PROFILES = d;
    const list = d.profiles || [];
    const grid = document.getElementById('fcProfilesGrid');
    if (!list.length) {
      grid.innerHTML = '<div class="muted tc" style="grid-column:1/-1;padding:24px;">暂无已保存配置，点击上方「新增订阅」或「导入 YAML」添加。</div>';
      return;
    }
    grid.innerHTML = list.map(p => {
      const ui = p.userinfo || {};
      const quotaHtml = ui.has_quota ? `
        <div>
          <div class="tnum fp-quota">
            <span>已用 ${fmtBytes(ui.used)} / ${fmtBytes(ui.total)}</span>
            <span class="muted">剩余 ${fmtBytes(ui.remaining)}</span>
          </div>
          <div class="kpi-bar"><span style="width:${Math.min(100, Math.round(ui.used_pct || 0))}%;"></span></div>
          ${ui.expire ? `<div class="muted tnum" style="font-size:0.72rem;margin-top:3px;">到期：${escAttr(fmtExpire(ui.expire))}</div>` : ''}
        </div>` : `<div class="muted" style="font-size:0.75rem;">未上报订阅流量头</div>`;
      let upTime = '--';
      if (p.updated_at) {
        const up = bjtClockParts(new Date(Number(p.updated_at) * 1000));
        const today = fmtBjtDate().slice(5);
        upTime = up.hour ? `${(up.month + '-' + up.day) === today ? '' : up.month + '-' + up.day + ' '}${up.hour}:${up.minute}` : '--';
      }
      const autoMin = Number(p.auto_update_minutes || 0);
      const autoTxt = p.type === 'url' ? ` · ${autoMin ? (autoMin % 60 === 0 ? autoMin / 60 + 'h' : autoMin + 'm') + ' 自动' : '手动更新'}` : '';
      return `<div class="fc-prof-card ${p.active ? 'active' : ''}">
        <div class="row-flex fp-head">
          <b class="fp-name" title="${escAttr(p.name || p.id)}">${escAttr(p.name || p.id)}</b>
          <div class="row-flex fp-badges">
            <span class="badge ${p.type === 'url' ? 'b-info' : 'b-dim'}">${p.type === 'url' ? '远程订阅' : '本地 YAML'}</span>
            ${p.active ? '<span class="badge b-primary">当前激活</span>' : ''}
          </div>
        </div>
        ${p.url_masked ? `<div class="muted mono fp-url" title="${escAttr(p.url_masked)}">${escAttr(p.url_masked)}</div>` : ''}
        <div class="row-flex tnum" style="gap:6px;">
          <span class="badge b-dim">${p.node_count || 0} 节点</span>
          <span class="badge b-dim">${p.group_count || 0} 策略组</span>
          <span class="badge b-dim">${p.rule_count || 0} 规则</span>
        </div>
        ${quotaHtml}
        <div class="muted tnum" style="font-size:0.73rem;">更新 ${escAttr(upTime)}${escAttr(autoTxt)}</div>
        <div class="row-flex fp-actions" style="margin-top:auto;">
          ${!p.active ? `<button class="btn btn-primary btn-sm fp-activate" data-pid="${escAttr(p.id)}" onclick="activateFcProfile(this.dataset.pid)">启用</button>` : ''}
          ${p.type === 'url' ? `<button class="btn btn-tonal btn-sm" data-pid="${escAttr(p.id)}" onclick="refreshFcProfile(this.dataset.pid)">更新</button>` : ''}
          <button class="btn btn-ghost btn-sm" data-pid="${escAttr(p.id)}" data-pname="${escAttr(p.name || p.id)}" onclick="editFcProfileYaml(this.dataset.pid, this.dataset.pname)">编辑 YAML</button>
          <button class="btn btn-ghost btn-sm" data-pid="${escAttr(p.id)}" onclick="openFcProfileMetaModal(this.dataset.pid)">设置</button>
          <button class="btn btn-red btn-sm" data-pid="${escAttr(p.id)}" onclick="deleteFcProfile(this.dataset.pid)">删除</button>
        </div>
      </div>`;
    }).join('');
  } catch (e) { toast(e.message); }
}

function openFcUrlProfileModal() {
  document.getElementById('fcUrlProfName').value = '';
  document.getElementById('fcUrlProfUrl').value = '';
  document.getElementById('fcUrlProfAutoMin').value = '720';
  openModal('modalFcUrlProfile');
}
async function saveFcUrlProfile() {
  const name = document.getElementById('fcUrlProfName').value.trim();
  const url = document.getElementById('fcUrlProfUrl').value.trim();
  const auto_update_minutes = Number(document.getElementById('fcUrlProfAutoMin').value || 0);
  if (!url) return toast('请输入订阅链接');
  try {
    const r = await api('/__zy/admin/mihomo/profiles/url', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ name, url, auto_update_minutes, activate: true })
    });
    toast(r.reload_message || '已拉取并激活订阅');
    closeModal('modalFcUrlProfile');
    loadFcProfiles();
    loadMihomoTab(true);
  } catch (e) { toast(e.message); }
}
function openFcYamlProfileModal() {
  document.getElementById('fcYamlModalTitle').textContent = '导入本地 YAML 配置';
  document.getElementById('fcYamlProfId').value = '';
  document.getElementById('fcYamlProfName').value = 'FlClash 本地配置';
  document.getElementById('fcYamlProfContent').value = '';
  openModal('modalFcYamlProfile');
}
async function editFcProfileYaml(pid, pname) {
  try {
    const r = await api(`/__zy/admin/mihomo/profiles/${encodeURIComponent(pid)}/yaml`);
    document.getElementById('fcYamlModalTitle').textContent = `查看 / 编辑 YAML：${pname}`;
    document.getElementById('fcYamlProfId').value = pid;
    document.getElementById('fcYamlProfName').value = r.name || pname;
    document.getElementById('fcYamlProfContent').value = r.yaml || '';
    openModal('modalFcYamlProfile');
  } catch (e) { toast(e.message); }
}
async function saveFcYamlProfile() {
  const id = document.getElementById('fcYamlProfId').value.trim() || undefined;
  const name = document.getElementById('fcYamlProfName').value.trim() || 'FlClash 本地配置';
  const yaml = document.getElementById('fcYamlProfContent').value.trim();
  if (!yaml) return toast('YAML 内容不能为空');
  try {
    const r = await api('/__zy/admin/mihomo/profiles/yaml', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ id, name, yaml, activate: true })
    });
    toast(r.reload_message || 'YAML 已保存并热重载');
    closeModal('modalFcYamlProfile');
    loadFcProfiles();
    loadMihomoTab(true);
  } catch (e) { toast(e.message); }
}
async function activateFcProfile(pid) {
  try {
    const r = await api(`/__zy/admin/mihomo/profiles/${encodeURIComponent(pid)}/activate`, { method: 'POST' });
    toast(r.reload_message || '已切换激活配置');
    loadFcProfiles();
    loadMihomoTab(true);
  } catch (e) { toast(e.message); }
}
async function refreshFcProfile(pid) {
  toast('正在更新订阅...');
  try {
    const r = await api(`/__zy/admin/mihomo/profiles/${encodeURIComponent(pid)}/refresh`, { method: 'POST' });
    toast(r.reload_message || '订阅已更新');
    loadFcProfiles();
    loadMihomoTab(true);
  } catch (e) { toast(e.message); }
}
async function refreshAllFcProfiles() {
  toast('正在刷新全部远程订阅...');
  try {
    await api('/__zy/admin/mihomo/profiles/refresh-all', { method: 'POST' });
    toast('全部订阅刷新完成');
    loadFcProfiles();
    loadMihomoTab(true);
  } catch (e) { toast(e.message); }
}
function openFcProfileMetaModal(pid) {
  const list = (window._FL_PROFILES && window._FL_PROFILES.profiles) || [];
  const p = list.find(x => x.id === pid);
  if (!p) return;
  document.getElementById('fcMetaProfId').value = pid;
  document.getElementById('fcMetaProfName').value = p.name || '';
  document.getElementById('fcMetaProfAutoMin').value = p.auto_update_minutes ?? 720;
  document.getElementById('fcMetaProfUrl').value = '';
  openModal('modalFcProfileMeta');
}
async function saveFcProfileMeta() {
  const pid = document.getElementById('fcMetaProfId').value;
  const payload = {
    name: document.getElementById('fcMetaProfName').value.trim(),
    auto_update_minutes: Number(document.getElementById('fcMetaProfAutoMin').value || 0),
  };
  const u = document.getElementById('fcMetaProfUrl').value.trim();
  if (u) payload.url = u;
  try {
    await api(`/__zy/admin/mihomo/profiles/${encodeURIComponent(pid)}`, {
      method: 'PATCH', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
    });
    toast('已更新配置设置');
    closeModal('modalFcProfileMeta');
    loadFcProfiles();
  } catch (e) { toast(e.message); }
}
async function deleteFcProfile(pid) {
  if (!confirm('确认删除该配置？')) return;
  try {
    await api(`/__zy/admin/mihomo/profiles/${encodeURIComponent(pid)}`, { method: 'DELETE' });
    toast('已删除配置');
    loadFcProfiles();
  } catch (e) { toast(e.message); }
}
function openFcOverrideModal() {
  const rules = (window._FL_PROFILES && window._FL_PROFILES.override_rules) || [];
  document.getElementById('fcOverrideRulesInput').value = rules.join('\n');
  openModal('modalFcOverrideRules');
}
function insertAnthropicOverrideRule() {
  const ta = document.getElementById('fcOverrideRulesInput');
  const line = 'DOMAIN-SUFFIX,anthropic.com,静态家宽组';
  ta.value = ta.value.trim() ? `${line}\n${ta.value}` : line;
}
async function saveFcOverrideRules() {
  const rules = document.getElementById('fcOverrideRulesInput').value.split('\n').map(s => s.trim()).filter(Boolean);
  try {
    await api('/__zy/admin/mihomo/override-rules', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ rules })
    });
    toast(`已保存 ${rules.length} 条前置分流规则并热重载`);
    closeModal('modalFcOverrideRules');
    loadFcProfiles();
  } catch (e) { toast(e.message); }
}

/* --- 4.4 Connections --- */
function toggleFcConnPause() {
  window._FL_STATE.connPaused = !window._FL_STATE.connPaused;
  const b = document.getElementById('fcConnPauseBtn');
  b.textContent = window._FL_STATE.connPaused ? '恢复刷新' : '暂停刷新';
  b.className = window._FL_STATE.connPaused ? 'btn btn-tonal btn-sm' : 'btn btn-ghost btn-sm';
}
async function loadFcConnections(silent = false) {
  const q = encodeURIComponent(document.getElementById('fcConnSearch')?.value.trim() || '');
  try {
    const d = await api(`/__zy/admin/mihomo/connections?search=${q}`);
    document.getElementById('fcConnMeta').textContent =
      `${d.count || 0} 条活跃连接 · 累计 ↓ ${fmtBytes(d.download_total)} / ↑ ${fmtBytes(d.upload_total)} · 内存 ${fmtBytes(d.memory_bytes)}`;
    const rows = (d.connections || []).map(c => {
      const chainParts = [c.rule, ...(c.chains || [])].filter(Boolean);
      const chainHtml = chainParts.map((x, idx) =>
        `<span class="badge ${idx === chainParts.length - 1 ? 'b-primary' : (idx === 0 ? 'b-info' : 'b-dim')}">${escAttr(x)}</span>`
      ).join('<span class="fc-chain-arrow">→</span>');
      return `<tr>
        <td><b class="mono" style="font-size:0.79rem;">${escAttr(c.destination || '--')}</b><div class="muted mono" style="font-size:0.71rem;">${escAttr((c.network || '').toUpperCase())}</div></td>
        <td><div class="fc-chain">${chainHtml || '--'}</div></td>
        <td class="tc tnum nowrap">↓${fmtBytes(c.download)} / ↑${fmtBytes(c.upload)}</td>
        <td class="tc nowrap"><button class="btn btn-red btn-sm" data-cid="${escAttr(c.id)}" onclick="closeOneFcConn(this.dataset.cid)" title="断开此连接">×</button></td>
      </tr>`;
    }).join('');
    document.getElementById('fcConnsTable').innerHTML =
      '<thead><tr><th>目标主机</th><th>规则与策略链路</th><th class="tc">流量</th><th class="tc">断开</th></tr></thead><tbody>' +
      (rows || '<tr><td colspan="4" class="muted tc">暂无活跃连接</td></tr>') + '</tbody>';
  } catch (e) { if (!silent) toast(e.message); }
}
async function closeOneFcConn(id) {
  try {
    await api(`/__zy/admin/mihomo/connections/${encodeURIComponent(id)}`, { method: 'DELETE' });
    loadFcConnections(true);
  } catch (e) { toast(e.message); }
}
async function closeAllFcConnections() {
  try {
    const r = await api('/__zy/admin/mihomo/close-connections', { method: 'POST' });
    toast(r.message || '已断开全部活跃连接');
    if (window._FL_STATE.subTab === 'connections') loadFcConnections(true);
    loadMihomoTab(true);
  } catch (e) { toast(e.message); }
}

/* --- 4.5 Logs --- */
function setFcLogLevel(lv) {
  window._FL_STATE.logLevel = lv;
  document.querySelectorAll('[data-fclv]').forEach(b => {
    b.className = b.dataset.fclv === lv ? 'btn btn-tonal btn-sm' : 'btn btn-ghost btn-sm';
  });
  loadFcLogs(false);
}
async function loadFcLogs(silent = false) {
  const lv = encodeURIComponent(window._FL_STATE.logLevel || 'all');
  const q = encodeURIComponent(document.getElementById('fcLogSearch')?.value.trim() || '');
  try {
    const d = await api(`/__zy/admin/mihomo/logs?level=${lv}&search=${q}&limit=150`);
    const list = d.logs || [];
    const box = document.getElementById('fcLogsStream');
    if (!list.length) {
      box.innerHTML = '<div class="muted tc" style="padding:20px;">暂无符合条件的内核日志</div>';
      return;
    }
    box.innerHTML = list.map(l => {
      const ts = l.ts ? new Date(l.ts * 1000).toLocaleTimeString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' }) : '--:--:--';
      const tp = String(l.type || 'info').toLowerCase();
      return `<div class="fc-log-line">
        <span class="muted tnum" style="flex-shrink:0;">${escAttr(ts)}</span>
        <span class="fc-lv-${escAttr(tp)}" style="width:54px;flex-shrink:0;">${escAttr(tp.toUpperCase())}</span>
        <span style="word-break:break-all;">${escAttr(l.payload || '')}</span>
      </div>`;
    }).join('');
  } catch (e) { if (!silent) toast(e.message); }
}
async function clearFcLogs() {
  try {
    await api('/__zy/admin/mihomo/logs/clear', { method: 'POST' });
    toast('已清空内核日志缓存');
    loadFcLogs(true);
  } catch (e) { toast(e.message); }
}

async function loadMihomoTab(silent = false) {
  if (!window._FC_SVC.loaded && !window._FC_SVC.loading) { renderFcServices(); loadFcServices(); }
  try {
    const d = await api('/__zy/admin/mihomo/status');
    window._FL_STATE.data = d;
    renderFcDashboard(d);
    if (window._FL_STATE.subTab === 'proxies' || !silent) renderFcProxies();
  } catch (e) {
    if (!silent) toast(e.message);
  }
}

/* ==================== VPS监控: dual nodes + 7-day history ==================== */
const NODE_SVC_KEYS = [['gateway', 'gateway'], ['aistudio_api', 'aistudio-api'], ['mihomo', 'mihomo'], ['cloudflared', 'cloudflared']];
function vmNum(v) { const n = Number(v); return Number.isFinite(n) ? n : 0; }
function fmtKbps(k) { k = vmNum(k); return k >= 1024 ? (k / 1024).toFixed(2) + ' MB/s' : k.toFixed(1) + ' KB/s'; }
function fmtUptimeSec(sec) {
  sec = vmNum(sec);
  if (!sec) return '--';
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  if (d) return `${d} 天 ${h} 小时`;
  if (h) return `${h} 小时 ${m} 分`;
  return `${Math.max(1, m)} 分钟`;
}
function vmPrimaryNodeId(byId) {
  const map = byId || window._ADM_LAST_NODES || {};
  const ps = window._ADM_PS || {};
  if (ps.primary_node) return String(ps.primary_node);
  const flagged = Object.values(map).find(n => n && n.is_primary);
  if (flagged && flagged.node_id) return String(flagged.node_id);
  return ps.node_id ? String(ps.node_id) : '';
}
function vmSortNodes(list, byId) {
  const pri = vmPrimaryNodeId(byId);
  return list.slice().sort((a, b) => {
    const ka = String(a), kb = String(b);
    const pa = pri && ka === pri ? 0 : 1;
    const pb = pri && kb === pri ? 0 : 1;
    if (pa !== pb) return pa - pb;
    return ka.localeCompare(kb);
  });
}
function syncLogNodeOptions(nodeIds) {
  const sel = document.getElementById('logNodeSel');
  if (!sel) return;
  const ids = Array.from(new Set((nodeIds || []).map(x => String(x || '').trim()).filter(x => x && x !== '本机')));
  const prev = sel.value;
  const wanted = [''].concat(ids);
  if (prev && !wanted.includes(prev)) wanted.push(prev);
  const curOpts = Array.from(sel.options).map(o => o.value);
  if (curOpts.length === wanted.length && curOpts.every((v, i) => v === wanted[i])) return;
  sel.innerHTML = wanted.map(v => `<option value="${escAttr(v)}">${escAttr(v || '当前节点')}</option>`).join('');
  sel.value = prev;
}
function nodeBar(label, percent, text, sub) {
  const p = Math.max(0, Math.min(100, vmNum(percent)));
  const cls = p >= 90 ? ' err' : (p >= 75 ? ' warn' : '');
  return `<div class="nd-bar">
    <div class="nd-bar-top"><span>${label}</span><span class="tnum">${text}</span></div>
    <div class="nd-track"><span class="nd-fill${cls}" style="width:${p.toFixed(1)}%"></span></div>
    ${sub ? `<div class="nd-sub">${sub}</div>` : ''}
  </div>`;
}
function renderDualNodes(d) {
  const grid = document.getElementById('dualNodesGrid');
  if (!grid) return;
  let nodes = Array.isArray(d && d.nodes) ? d.nodes.filter(n => n && typeof n === 'object') : [];
  if (!nodes.length) {
    const ps = (d && d.peer_sync) || {};
    nodes = [{ node_id: ps.node_id || '本机', role: ps.role || 'primary', is_current: true, online: true, vps: (d && d.vps) || {}, services: (d && d.services) || {} }];
  }
  const cur = nodes.find(n => n.is_current);
  if (cur && cur.node_id) window._ADM_CUR_NODE = cur.node_id;
  const byId = {};
  nodes.forEach(n => { byId[String(n.node_id || '')] = n; });
  window._ADM_LAST_NODES = byId;
  const ps = window._ADM_PS || {};
  const primaryNode = vmPrimaryNodeId(byId);
  const ordered = vmSortNodes(Object.keys(byId), byId).map(k => byId[k]);
  syncLogNodeOptions(ordered.map(n => n.node_id));
  grid.innerHTML = ordered.map(n => {
    const id = String(n.node_id || '未知节点');
    const v = n.vps || {};
    const online = n.online !== false;
    const title = id;
    const isPrimary = n.is_primary != null ? Boolean(n.is_primary) : Boolean(primaryNode && id === primaryNode);
    const tunnelState = n.tunnel_state || ps.tunnel_state || '';
    let roleBadge = isPrimary
      ? '<span class="badge b-primary">主站 · 承接公网</span>'
      : (tunnelState === 'failover' ? '<span class="badge b-warn">应急接管中</span>' : '<span class="badge b-standby">热备待命</span>');
    if (n.is_current) roleBadge += '<span class="badge b-dim">当前命中</span>';
    const promoteBtn = isPrimary ? '' : `<button type="button" class="btn btn-ghost btn-sm nd-promote" data-node="${escAttr(id)}" onclick="setClusterPrimary(this.dataset.node, this)">设为主站</button>`;
    const st = online
      ? '<span class="dot-st dot-ok">在线</span>'
      : `<span class="dot-st nd-off">离线 · ${escAttr(peerAgo(n.last_seen_at))}</span>`;
    const cpuP = vmNum(v.cpu_percent);
    const cpuQuota = vmNum(v.cpu_quota_percent);
    const quotaScale = Boolean(v.is_container_quota) && cpuQuota > 100;
    const cpuBarP = quotaScale ? Math.min(100, (cpuP / cpuQuota) * 100) : cpuP;
    const cpuText = quotaScale ? `${cpuP.toFixed(1)}% / ${cpuQuota}%` : `${cpuP.toFixed(1)}%`;
    const cpuSub = v.is_container_quota && v.cpu_quota_percent
      ? `容器配额 ${vmNum(v.cpu_quota_percent)}%${v.cpu_cores ? ' · ' + v.cpu_cores + ' 核' : ''}`
      : (v.cpu_cores ? `${v.cpu_cores} 核心` : '');
    const memP = v.mem_percent != null ? vmNum(v.mem_percent) : (vmNum(v.mem_total_mb) ? vmNum(v.mem_used_mb) / vmNum(v.mem_total_mb) * 100 : 0);
    const diskP = v.disk_percent != null ? vmNum(v.disk_percent) : (vmNum(v.disk_total_gb) ? vmNum(v.disk_used_gb) / vmNum(v.disk_total_gb) * 100 : 0);
    const svcs = n.services || {};
    const svcHtml = NODE_SVC_KEYS.map(([k, label]) => {
      const info = svcs[k] || (k === 'aistudio_api' ? svcs.aistudio : null);
      if (!info) return `<span class="nd-svc unknown" title="未上报">${label}</span>`;
      if (info.standby === true || info.detail === '热备待命') return `<span class="nd-svc standby" title="${escAttr(info.detail || '热备待命')}">${label}</span>`;
      return `<span class="nd-svc ${info.online ? 'ok' : 'err'}" title="${escAttr(info.detail || (info.online ? '在线' : '离线'))}">${label}</span>`;
    }).join('');
    return `<div class="card nd-card${online ? '' : ' offline'}${n.is_current ? ' current' : ''}">
      <div class="nd-head">
        <div class="nd-title"><b>${escAttr(title)}</b>${v.hostname ? `<span class="muted mono" style="font-size:0.72rem;">${escAttr(v.hostname)}</span>` : ''}</div>
        <div class="nd-badges">${roleBadge}${st}</div>
      </div>
      <div class="nd-bars">
        ${nodeBar('CPU', cpuBarP, cpuText, cpuSub)}
        ${nodeBar('内存', memP, `${vmNum(v.mem_used_mb)} / ${vmNum(v.mem_total_mb)} MB`, '')}
        ${nodeBar('磁盘', diskP, `${vmNum(v.disk_used_gb)} / ${vmNum(v.disk_total_gb)} GB`, '')}
      </div>
      <div class="nd-meta">
        <span>Rx <b class="tnum">${fmtKbps(v.net_rx_kbps)}</b></span>
        <span>Tx <b class="tnum">${fmtKbps(v.net_tx_kbps)}</b></span>
        <span>运行 <b class="tnum">${fmtUptimeSec(v.gateway_uptime_sec)}</b></span>
      </div>
      <div class="nd-svcs">${svcHtml}</div>
      ${promoteBtn ? `<div class="nd-actions">${promoteBtn}</div>` : ''}
    </div>`;
  }).join('');
}

const VPS_HIST = { range: '24h', metric: 'cpu', data: null, error: '', seq: 0, loadedAt: 0 };
async function setClusterPrimary(nodeId, btn) {
  if (!nodeId) return;
  if (!confirm(`确认将 ${nodeId} 设为主站？公网流量将切换到该节点。`)) return;
  if (btn) btn.disabled = true;
  try {
    const r = await api('/__zy/admin/cluster/primary', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ node_id: nodeId })
    });
    toast((r && r.message) || `正在切换主站至 ${nodeId}…`);
    loadMonitorTab(true);
    setTimeout(() => loadMonitorTab(true), 2500);
  } catch (e) { toast(e.message); }
  finally { if (btn) btn.disabled = false; }
}
const VH_COLORS = ['var(--primary)', '#38bdf8', '#a78bfa', '#f59e0b'];
function setVpsHistRange(r) {
  VPS_HIST.range = ['1h', '24h', '7d'].includes(r) ? r : '24h';
  document.querySelectorAll('#vhRangeSeg [data-vh-range]').forEach(b => b.classList.toggle('active', b.dataset.vhRange === VPS_HIST.range));
  loadVpsHistory();
}
function setVpsHistMetric(m) {
  VPS_HIST.metric = ['cpu', 'mem', 'net', 'req'].includes(m) ? m : 'cpu';
  document.querySelectorAll('#vhMetricSeg [data-vh-metric]').forEach(b => b.classList.toggle('active', b.dataset.vhMetric === VPS_HIST.metric));
  renderVpsHistory();
}
async function loadVpsHistory() {
  const seq = ++VPS_HIST.seq;
  try {
    const r = await api(`/__zy/admin/vps/history?range=${encodeURIComponent(VPS_HIST.range)}`);
    VPS_HIST.loadedAt = Date.now();
    if (seq !== VPS_HIST.seq) return;
    VPS_HIST.data = (r && typeof r === 'object') ? r : null;
    VPS_HIST.error = '';
  } catch (e) {
    if (seq !== VPS_HIST.seq) return;
    VPS_HIST.data = null;
    VPS_HIST.error = (e && e.message) || '历史接口暂不可用';
  }
  renderVpsHistory();
}
function vhTs(t) { t = vmNum(t); return t > 1e12 ? t / 1000 : t; }
function vhFmtTime(ts, range) {
  const p = bjtClockParts(new Date(ts * 1000));
  return range === '7d' ? `${p.month || '--'}-${p.day || '--'}` : `${p.hour || '--'}:${p.minute || '--'}`;
}
function vhFmtVal(v, metric) {
  if (metric === 'cpu' || metric === 'mem') return vmNum(v).toFixed(1) + '%';
  if (metric === 'net') return fmtKbps(v);
  return String(Math.round(vmNum(v)));
}
function vhNiceMax(v) {
  if (v <= 0) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  const f = v / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p;
}
function vhValue(pt, metric) {
  if (metric === 'cpu') return vmNum(pt.cpu_percent);
  if (metric === 'mem') return pt.mem_percent != null ? vmNum(pt.mem_percent) : 0;
  if (metric === 'net') return vmNum(pt.net_rx_kbps) + vmNum(pt.net_tx_kbps);
  return vmNum(pt.req_ok);
}
function renderVpsHistory() {
  const chart = document.getElementById('vhChart');
  const legend = document.getElementById('vhLegend');
  const summary = document.getElementById('vhSummary');
  if (!chart) return;
  const metric = VPS_HIST.metric, range = VPS_HIST.range;
  const series = (VPS_HIST.data && VPS_HIST.data.series && typeof VPS_HIST.data.series === 'object') ? VPS_HIST.data.series : {};
  const nodeIds = vmSortNodes(Object.keys(series).filter(k => Array.isArray(series[k]) && series[k].length));
  const lines = [];
  nodeIds.forEach((id, i) => {
    const pts = series[id].map(p => ({ t: vhTs(p.ts), v: vhValue(p, metric), raw: p })).filter(p => p.t > 0).sort((a, b) => a.t - b.t);
    if (!pts.length) return;
    const color = VH_COLORS[i % VH_COLORS.length];
    lines.push({ id, label: id, color, pts, fill: i === 0 ? 'strong' : 'soft' });
    if (metric === 'req') {
      const errPts = pts.map(p => ({ t: p.t, v: vmNum(p.raw.req_err) }));
      if (errPts.some(p => p.v > 0)) lines.push({ id: id + '-err', label: id + ' 异常', color: 'var(--err)', pts: errPts, dash: true });
    }
  });
  if (!lines.length) {
    chart.innerHTML = `<div class="vh-empty">${VPS_HIST.error ? '历史数据暂不可用：' + escAttr(VPS_HIST.error) : '所选时间范围内暂无采样数据'}</div>`;
    if (legend) legend.innerHTML = '';
    if (summary) summary.innerHTML = '';
    return;
  }
  const W = 720, H = 240, L = 52, Rp = 12, T = 12, B = 28;
  let tMin = Infinity, tMax = -Infinity, vMax = 0;
  lines.forEach(ln => ln.pts.forEach(p => { tMin = Math.min(tMin, p.t); tMax = Math.max(tMax, p.t); vMax = Math.max(vMax, p.v); }));
  if (tMax <= tMin) tMax = tMin + 1;
  const quotaOf = id => {
    const qm = VPS_HIST.data && VPS_HIST.data.quota_map;
    if (qm && qm[id] != null) return vmNum(qm[id]);
    const ln = window._ADM_LAST_NODES && window._ADM_LAST_NODES[id];
    return ln && ln.vps && ln.vps.is_container_quota ? vmNum(ln.vps.cpu_quota_percent) : 0;
  };
  const maxQuota = metric === 'cpu' ? Math.max(0, ...nodeIds.map(quotaOf)) : 0;
  const yMax = metric === 'cpu'
    ? Math.max(100, maxQuota, Math.ceil(vMax / 25) * 25)
    : (metric === 'mem' ? 100 : vhNiceMax(vMax * 1.1));
  const x = t => L + (t - tMin) / (tMax - tMin) * (W - L - Rp);
  const y = v => T + (1 - Math.min(v, yMax) / yMax) * (H - T - B);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="负载趋势"><defs>`;
  lines.forEach((ln, i) => {
    svg += `<linearGradient id="vhGrad${i}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" style="stop-color:${ln.color};stop-opacity:${ln.fill === 'strong' ? 0.28 : 0.12}"/><stop offset="100%" style="stop-color:${ln.color};stop-opacity:0"/></linearGradient>`;
  });
  svg += '</defs>';
  for (let g = 0; g <= 4; g++) {
    const gv = yMax * g / 4, gy = y(gv);
    svg += `<line class="vh-grid" x1="${L}" x2="${W - Rp}" y1="${gy.toFixed(1)}" y2="${gy.toFixed(1)}"/>`;
    svg += `<text class="vh-axis" x="${L - 6}" y="${(gy + 3).toFixed(1)}" text-anchor="end">${escAttr(vhFmtVal(gv, metric))}</text>`;
  }
  for (let k = 0; k <= 4; k++) {
    const tt = tMin + (tMax - tMin) * k / 4;
    const anchor = k === 0 ? 'start' : (k === 4 ? 'end' : 'middle');
    svg += `<text class="vh-axis" x="${x(tt).toFixed(1)}" y="${H - 8}" text-anchor="${anchor}">${escAttr(vhFmtTime(tt, range))}</text>`;
  }
  if (metric === 'cpu') {
    nodeIds.forEach((id, i) => {
      const q = quotaOf(id);
      if (q > 100) svg += `<line x1="${L}" x2="${W - Rp}" y1="${y(q).toFixed(1)}" y2="${y(q).toFixed(1)}" style="stroke:${VH_COLORS[i % VH_COLORS.length]};opacity:.45" stroke-dasharray="3 5" vector-effect="non-scaling-stroke"><title>${escAttr(id)} 配额 ${q}%</title></line>`;
    });
  }
  lines.forEach((ln, i) => {
    const d = ln.pts.map((p, j) => `${j ? 'L' : 'M'}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join(' ');
    if (ln.fill) {
      const base = y(0).toFixed(1);
      svg += `<path d="${d} L${x(ln.pts[ln.pts.length - 1].t).toFixed(1)},${base} L${x(ln.pts[0].t).toFixed(1)},${base} Z" fill="url(#vhGrad${i})" stroke="none"/>`;
    }
    svg += `<path d="${d}" fill="none" style="stroke:${ln.color}" stroke-width="${ln.dash ? 1.4 : 2}" stroke-linejoin="round" stroke-linecap="round"${ln.dash ? ' stroke-dasharray="4 4"' : ''} vector-effect="non-scaling-stroke"/>`;
    const last = ln.pts[ln.pts.length - 1];
    svg += `<circle cx="${x(last.t).toFixed(1)}" cy="${y(last.v).toFixed(1)}" r="3" style="fill:${ln.color}"><title>${escAttr(ln.label)} · ${escAttr(vhFmtVal(last.v, metric))}</title></circle>`;
  });
  svg += '</svg>';
  chart.innerHTML = svg;
  const metricNote = metric === 'net' ? '（Rx + Tx 总吞吐）' : (metric === 'req' ? '（实线成功 / 虚线异常）' : '');
  if (legend) legend.innerHTML = lines.map(ln =>
    `<span class="vh-leg"><i style="background:${ln.color};${ln.dash ? 'opacity:.7;' : ''}"></i>${escAttr(ln.label)}</span>`).join('') +
    (metricNote ? `<span class="muted" style="font-size:0.72rem;">${metricNote}</span>` : '');
  if (summary) summary.innerHTML = lines.filter(ln => !ln.dash).map(ln => {
    const vals = ln.pts.map(p => p.v);
    let cur = vals[vals.length - 1];
    const live = window._ADM_LAST_NODES && window._ADM_LAST_NODES[ln.id];
    if (metric === 'cpu' && live && live.vps && live.vps.cpu_percent != null) cur = vmNum(live.vps.cpu_percent);
    const peak = Math.max(...vals), mean = vals.reduce((a, b) => a + b, 0) / vals.length;
    let extra = '';
    if (metric === 'req') {
      const errSum = ln.pts.reduce((a, p) => a + vmNum(p.raw.req_err), 0);
      const okSum = vals.reduce((a, b) => a + b, 0);
      extra = `<span>累计成功 <b class="tnum">${Math.round(okSum)}</b></span><span>累计异常 <b class="tnum" style="color:${errSum ? 'var(--err)' : 'inherit'};">${Math.round(errSum)}</b></span>`;
    }
    return `<div class="vh-sum"><span class="vh-leg"><i style="background:${ln.color};"></i><b>${escAttr(ln.label)}</b></span>
      <span>当前 <b class="tnum">${escAttr(vhFmtVal(cur, metric))}</b></span>
      <span>峰值 <b class="tnum">${escAttr(vhFmtVal(peak, metric))}</b></span>
      <span>均值 <b class="tnum">${escAttr(vhFmtVal(mean, metric))}</b></span>${extra}</div>`;
  }).join('');
}

/* ==================== 5. PURE MONITOR DASHBOARD ==================== */
async function loadMonitorTab(silent = false) {
  try {
    const d = await api('/__zy/admin/overview');
    renderPeerCluster(d.peer_sync, d.peer_remote_status);
    try { renderDualNodes(d); } catch (e) { console.warn('dual nodes render failed', e); }
    if (!silent || !VPS_HIST.loadedAt || Date.now() - VPS_HIST.loadedAt > 60000) loadVpsHistory();
    else renderVpsHistory();
    const v = d.vps || {};
    const s = d.summary || {};
    document.getElementById('vpsKpis').innerHTML = `
      <div class="kpi surface"><div class="lbl">CPU 负载</div><div class="val">${v.cpu_percent}%</div><div class="kpi-sub">${v.is_container_quota ? `配额 ${v.cpu_quota_percent}% (${v.cpu_cores} 核)` : `${v.cpu_cores} 核心`}</div></div>
      <div class="kpi surface"><div class="lbl">内存占用</div><div class="val">${v.mem_used_mb} MB</div><div class="kpi-sub">总计 ${v.mem_total_mb} MB</div></div>
      <div class="kpi surface"><div class="lbl">磁盘占用</div><div class="val">${v.disk_used_gb} GB</div><div class="kpi-sub">总计 ${v.disk_total_gb} GB</div></div>
      <div class="kpi surface"><div class="lbl">实时网速 (↓ / ↑)</div><div class="val">${v.net_rx_kbps} / ${v.net_tx_kbps}</div><div class="kpi-sub">KB/s</div></div>
      <div class="kpi surface"><div class="lbl">社区成员</div><div class="val">${s.discord_users_total || 0}</div><div class="kpi-sub">已验证身份</div></div>
      <div class="kpi surface"><div class="lbl">活跃密钥</div><div class="val">${s.keys_active || 0} / ${s.keys_total || 0}</div><div class="kpi-sub">启用 / 总数</div></div>
      <div class="kpi surface"><div class="lbl">今日成功</div><div class="val" style="color:var(--primary-ink);">${s.today_success || 0}</div><div class="kpi-sub">北京时间 ${escAttr(s.bjt_date || fmtBjtDate())}</div></div>
      <div class="kpi surface"><div class="lbl">今日异常</div><div class="val">${s.today_errors || 0}</div><div class="kpi-sub">非 200 响应</div></div>
    `;
    const svcs = d.services || {};
    document.getElementById('svcHealth').innerHTML = Object.entries(svcs).map(([k, info]) => `
      <div class="kpi">
        <div class="lbl">${escAttr(k)}</div>
        <div class="val" style="font-size:0.96rem;">
          <span class="dot-st ${info.online ? 'dot-ok' : 'dot-err'}">${info.online ? '在线' : '离线'}</span>
        </div>
        <div class="kpi-sub mono" title="${escAttr(info.detail || '')}">${escAttr(info.detail || '--')}</div>
      </div>
    `).join('');

  } catch (e) { if (!silent) toast(e.message); }
}
async function saveStrategy() {
  const sel = document.getElementById('rotatorStrategySel');
  if (!sel) return;
  const strategy = sel.value;
  try {
    await api('/__zy/admin/rotator/strategy', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ strategy })
    });
    toast('已切换策略: ' + strategy);
    loadAccountsTab();
  } catch (e) { toast(e.message); }
}

async function reverifyDiscordUser(did) {
  try {
    const r = await api(`/__zy/admin/discord-users/${encodeURIComponent(did)}/reverify`, { method: 'POST' });
    toast(r.message || (r.verified ? '复核通过' : '复核未通过'));
    loadKeysTab();
  } catch (e) { toast(e.message); }
}
async function extendDiscordActivation(did) {
  try {
    await api(`/__zy/admin/discord-users/${encodeURIComponent(did)}`, {
      method: 'PATCH', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ extend_activation: true })
    });
    toast('已手动续满饭票周期');
    loadKeysTab();
  } catch (e) { toast(e.message); }
}
async function clearDiscordUaFlags(did) {
  try {
    await api(`/__zy/admin/discord-users/${encodeURIComponent(did)}`, {
      method: 'PATCH', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ clear_ua_flags: true })
    });
    toast('已清空可疑 UA 告警');
    loadKeysTab();
  } catch (e) { toast(e.message); }
}

async function quickPenaltyAction(did, action) {
  let reason = '';
  if (action === 'freeze_apply') {
    const r = prompt('请输入冻结申请窗口原因（可选）：', '管理员手动关闭申请窗口');
    if (r === null) return;
    reason = r.trim();
  }
  try {
    await api(`/__zy/admin/model-security/users/${encodeURIComponent(did)}/action`, {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ action, reason })
    });
    toast('操作已完成');
    loadKeysTab();
    if (['tab-audit', 'tab-blacklist'].some(id => { const el = document.getElementById(id); return el && el.classList.contains('active'); })) loadSecurityTab();
  } catch (e) { toast(e.message); }
}

function renderAppealsList(items) {
  const box = document.getElementById('secAppealsBox');
  const pendingCnt = (items || []).filter(a => a.status === 'pending').length;
  document.getElementById('secPendingAppealsBadge').textContent = `${pendingCnt} 待审`;
  if (!items || !items.length) {
    box.innerHTML = '<div class="muted tc" style="padding:10px 0;">暂无申诉工单</div>';
    return;
  }
  const stMap = { pending: ['b-warn', '待审核'], approved: ['b-ok', '已通过清零'], reduced: ['b-info', '已减免'], rejected: ['b-err', '已驳回'] };
  box.innerHTML = items.map(a => {
    const [cls, txt] = stMap[a.status] || ['b-dim', a.status];
    const snaps = (a.events_snapshot || []).slice(0, 4).map(ev => {
      const code = ev.reason_code || ev.reason || 'event';
      const detail = ev.snapshot ? (typeof ev.snapshot === 'string' ? ev.snapshot : JSON.stringify(ev.snapshot)) : '';
      return `<div class="muted mono" style="font-size:0.72rem;margin-top:2px;">• [${escAttr(code)}] ${escAttr(detail.slice(0, 140))}</div>`;
    }).join('');
    const isPending = a.status === 'pending';
    return `<div style="background:var(--surface-low);border:1px solid var(--border);border-radius:14px;padding:12px 14px;margin-bottom:9px;">
      <div class="row-flex" style="justify-content:space-between;margin-bottom:6px;">
        <div class="row-flex">
          <b>${escAttr(a.global_name || a.username)}</b>
          <span class="muted mono" style="font-size:0.75rem;">${escAttr(a.discord_id)}</span>
          <span class="badge ${a.frozen_at_submit ? 'b-err' : 'b-warn'} tnum">提交时 ${a.stacks_at_submit} 层${a.frozen_at_submit ? ' · 已冻结' : ''}</span>
          <span class="badge ${cls}">${txt}</span>
        </div>
        <span class="muted tnum" style="font-size:0.75rem;">${escAttr(fmtBjtTs(a.created_at))}</span>
      </div>
      <div style="font-size:0.84rem;margin-bottom:6px;"><b>申诉理由：</b>${escAttr(a.user_reason || '--')}</div>
      ${snaps ? `<div style="margin-bottom:8px;"><div class="muted" style="font-size:0.73rem;">系统抓拍违规快照：</div>${snaps}</div>` : ''}
      ${isPending ? `
        <div class="row-flex" style="margin-top:8px;">
          <input id="appealReply_${a.id}" placeholder="填写审核回复（选填，将展示给该成员）..." style="flex:1;min-width:200px;" />
          <button class="btn btn-green btn-sm" onclick="resolveAppeal(${a.id}, 'clear')">通过并清零解封</button>
          <button class="btn btn-tonal btn-sm" onclick="resolveAppeal(${a.id}, 'reduce')">减免 1 层</button>
          <button class="btn btn-red btn-sm" onclick="resolveAppeal(${a.id}, 'reject')">驳回申诉</button>
        </div>
      ` : (a.admin_reply ? `<div class="muted" style="font-size:0.78rem;">管理员回复：${escAttr(a.admin_reply)}</div>` : '')}
    </div>`;
  }).join('');
}

async function loadAppealsList() {
  const st = document.getElementById('appealFilterSel') ? document.getElementById('appealFilterSel').value : 'pending';
  try {
    const r = await api(`/__zy/admin/appeals?status=${encodeURIComponent(st)}`);
    renderAppealsList(r.items || []);
  } catch (e) { toast(e.message); }
}

async function resolveAppeal(appealId, decision) {
  const inp = document.getElementById(`appealReply_${appealId}`);
  const admin_reply = inp ? inp.value.trim() : '';
  try {
    await api(`/__zy/admin/appeals/${appealId}/resolve`, {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ decision, reduce_by: 1, admin_reply })
    });
    toast('申诉已裁决');
    loadSecurityTab();
  } catch (e) { toast(e.message); }
}

/* ==================== 6.5. MODEL SECURITY (UA AUDIT) ==================== */
async function loadSecurityTab() {
  try {
    const d = await api('/__zy/admin/model-security');
    const blPanel = document.getElementById('tab-blacklist');
    if (Array.isArray(d.banned_users) || (blPanel && blPanel.classList.contains('active'))) loadBlacklistBanned(d);
    const mode = d.mode || 'audit';
    document.getElementById('sec_mode').value = mode;
    document.getElementById('secModeBadge').textContent = mode;
    document.getElementById('sec_denylist').value = (d.denylist_patterns || []).join('\n');
    document.getElementById('sec_allowlist').value = (d.allowlist_patterns || []).join('\n');

    const selSt = document.getElementById('appealFilterSel') ? document.getElementById('appealFilterSel').value : 'pending';
    if (selSt === 'pending' && Array.isArray(d.pending_appeals)) {
      renderAppealsList(d.pending_appeals);
    } else {
      await loadAppealsList();
    }

    const penalized = d.penalized_users || [];
    document.getElementById('secPenalizedTable').innerHTML =
      '<thead><tr><th>成员</th><th class="tc">DEBUFF 层数</th><th class="tc">申请窗口</th><th>冻结/惩罚说明</th><th class="tc">操作</th></tr></thead><tbody>' +
      (penalized.map(u => `<tr>
        <td><b>${escAttr(u.global_name || u.username)}</b><div class="muted mono" style="font-size:0.75rem;">${escAttr(u.discord_id)}</div></td>
        <td class="tc tnum nowrap"><span class="badge ${u.penalty_stacks >= 3 ? 'b-err' : 'b-warn'}">${u.penalty_stacks || 0} 层</span></td>
        <td class="tc nowrap">${u.application_frozen ? '<span class="badge b-err">已冻结</span>' : '<span class="badge b-ok">开放</span>'}</td>
        <td class="muted" style="font-size:0.78rem;">${escAttr(u.freeze_reason || '--')}</td>
        <td class="tc"><div class="row-flex jc">
          <button class="btn btn-green btn-sm" data-did="${escAttr(u.discord_id)}" onclick="secUserAction(this.dataset.did, 'clear_penalties')">清零解封</button>
          <button class="btn btn-ghost btn-sm" data-did="${escAttr(u.discord_id)}" onclick="secUserAction(this.dataset.did, 'add_debuff')">+1 层</button>
          <button class="btn ${u.application_frozen ? 'btn-tonal' : 'btn-red'} btn-sm" data-did="${escAttr(u.discord_id)}" onclick="secUserAction(this.dataset.did, '${u.application_frozen ? 'unfreeze_apply' : 'freeze_apply'}')">${u.application_frozen ? '解冻' : '冻结'}</button>
        </div></td>
      </tr>`).join('') || '<tr><td colspan="5" class="muted tc">当前无带惩罚或冻结成员</td></tr>') + '</tbody>';

    const flagged = d.flagged_users || [];
    document.getElementById('secFlaggedCount').textContent = `${flagged.length} 人`;
    const fRows = flagged.map(u => {
      const recent = (u.recent_uas || []).slice(0, 3).map(x => `<span class="badge b-dim mono" style="font-size:0.71rem;" title="${escAttr(x)}">${escAttr(x.slice(0, 26))}</span>`).join(' ');
      return `<tr>
        <td><b>${escAttr(u.global_name || u.username)}</b><div class="muted mono" style="font-size:0.75rem;">${escAttr(u.discord_id)}</div></td>
        <td class="tc nowrap">${u.is_banned ? '<span class="badge b-err">已封禁</span>' : (u.guild_status === 'revoked' ? '<span class="badge b-warn">已吊销</span>' : '<span class="badge b-ok">正常</span>')}</td>
        <td class="tc tnum nowrap"><span class="badge b-err">${u.ua_flag_count || 0}</span></td>
        <td class="tc tnum nowrap">${u.recent_ips_count || 0}</td>
        <td><div class="mono" style="font-size:0.76rem;max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escAttr(u.last_flagged_ua || '')}">${escAttr(u.last_flagged_ua || '--')}</div><div style="margin-top:3px;display:flex;gap:3px;flex-wrap:wrap;">${recent}</div></td>
        <td class="tc"><div class="row-flex jc">
          <button class="btn btn-ghost btn-sm" data-did="${escAttr(u.discord_id)}" onclick="secUserAction(this.dataset.did, 'clear_flags')">清告警</button>
          <button class="btn btn-tonal btn-sm" data-did="${escAttr(u.discord_id)}" onclick="secUserAction(this.dataset.did, 'revoke_lease')">吊销饭票</button>
          <button class="btn ${u.is_banned ? 'btn-green' : 'btn-red'} btn-sm" data-did="${escAttr(u.discord_id)}" onclick="secUserAction(this.dataset.did, '${u.is_banned ? 'unban' : 'ban'}')">${u.is_banned ? '解封' : '封禁'}</button>
        </div></td>
      </tr>`;
    }).join('');
    document.getElementById('secFlaggedTable').innerHTML =
      '<thead><tr><th>成员</th><th class="tc">状态</th><th class="tc">告警数</th><th class="tc">今日IP</th><th>最近可疑 / 观测 UA</th><th class="tc">操作</th></tr></thead><tbody>' +
      (fRows || '<tr><td colspan="6" class="muted tc">暂无触发 UA 告警的成员</td></tr>') + '</tbody>';

    const obs = d.observed_uas || [];
    document.getElementById('secObservedCount').textContent = `${obs.length} 条`;
    const denySet = new Set(d.denylist_patterns || []);
    const allowSet = new Set(d.allowlist_patterns || []);
    const oRows = obs.map(o => {
      const ua = o.user_agent || '<empty>';
      const vCls = (o.verdict === 'flagged' || o.verdict === 'blocked') ? 'b-err' : (o.verdict === 'allowed' ? 'b-ok' : 'b-dim');
      const vTxt = o.verdict === 'blocked' ? '已拦截' : (o.verdict === 'flagged' ? '告警' : (o.verdict === 'allowed' ? '白名单' : '普通'));
      const inDeny = denySet.has(ua);
      const inAllow = allowSet.has(ua);
      const lastSeen = o.last_seen ? fmtBjtTs(o.last_seen) : '--';
      return `<tr>
        <td class="mono" style="max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escAttr(ua)}">${escAttr(ua)}</td>
        <td class="tc nowrap"><span class="badge ${vCls}">${vTxt}</span></td>
        <td class="mono muted" style="font-size:0.76rem;">${escAttr(o.matched_rule || '--')}</td>
        <td class="tc tnum nowrap">${o.request_count || 0}</td>
        <td class="tc tnum nowrap">${o.distinct_users || 0}</td>
        <td class="tc muted nowrap" style="font-size:0.76rem;">${escAttr(lastSeen)}</td>
        <td class="tc"><div class="row-flex jc">
          ${inAllow
            ? `<button class="btn btn-ghost btn-sm" data-ua="${escAttr(ua)}" onclick="secQuickRule('remove_allow', this.dataset.ua)">移白</button>`
            : `<button class="btn btn-tonal btn-sm" data-ua="${escAttr(ua)}" onclick="secQuickRule('allow', this.dataset.ua)">加白</button>`}
          ${inDeny
            ? `<button class="btn btn-ghost btn-sm" data-ua="${escAttr(ua)}" onclick="secQuickRule('remove_deny', this.dataset.ua)">移黑</button>`
            : `<button class="btn btn-red btn-sm" data-ua="${escAttr(ua)}" onclick="secQuickRule('deny', this.dataset.ua)">拉黑</button>`}
        </div></td>
      </tr>`;
    }).join('');
    document.getElementById('secObservedTable').innerHTML =
      '<thead><tr><th>User-Agent</th><th class="tc">判定</th><th>命中规则</th><th class="tc">请求数</th><th class="tc">用户数</th><th class="tc">最近出现</th><th class="tc">快捷规则</th></tr></thead><tbody>' +
      (oRows || '<tr><td colspan="7" class="muted tc">暂无 /v1 User-Agent 观测记录</td></tr>') + '</tbody>';
  } catch (e) { toast(e.message); }
}
async function saveSecurityPolicy() {
  const payload = {
    mode: document.getElementById('sec_mode').value,
    denylist_patterns: document.getElementById('sec_denylist').value,
    allowlist_patterns: document.getElementById('sec_allowlist').value,
  };
  try {
    await api('/__zy/admin/model-security/policy', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
    });
    toast('安全策略已保存');
    loadSecurityTab();
  } catch (e) { toast(e.message); }
}
async function secQuickRule(action, pattern) {
  try {
    await api('/__zy/admin/model-security/quick-rule', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ action, pattern })
    });
    toast('已更新 UA 规则');
    loadSecurityTab();
  } catch (e) { toast(e.message); }
}
async function secUserAction(did, action) {
  let reason = '';
  if (action === 'ban') {
    const r = prompt('请输入封禁原因（可选）：', '检测到异常脚本或聚合器转发');
    if (r === null) return;
    reason = r.trim();
  } else if (action === 'revoke_lease') {
    if (!confirm('确认吊销该用户的当前饭票？其酒馆调用将暂停直至重新核验。')) return;
  }
  try {
    await api(`/__zy/admin/model-security/users/${encodeURIComponent(did)}/action`, {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ action, reason })
    });
    toast('操作已完成');
    loadSecurityTab();
  } catch (e) { toast(e.message); }
}

/* ==================== 6/7/8. LOGS, SETTINGS, OPS ==================== */
async function loadLogsTab() {
  const q = encodeURIComponent(document.getElementById('logSearch').value.trim());
  try {
    const d = await api(`/__zy/admin/logs?limit=120&search=${q}`);
    const rows = (d.items || []).map(l => {
      const uaText = l.client_ua || '--';
      const uaHtml = `${l.ua_flagged ? '<span class="badge b-err" style="margin-right:4px;">UA告警</span>' : ''}<span class="mono muted" style="font-size:0.74rem;display:inline-block;max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;vertical-align:middle;" title="${escAttr(uaText)}">${escAttr(uaText)}</span>${l.client_ip ? `<div class="muted mono" style="font-size:0.72rem;">${escAttr(l.client_ip)}</div>` : ''}`;
      return `<tr>
      <td class="muted nowrap">${escAttr(fmtBjtTs(l.ts))}</td>
      <td><b>${escAttr(l.key_name)}</b></td>
      <td class="nowrap"><span class="badge b-info">${escAttr(l.protocol)}</span> <span class="mono">${escAttr(l.model)}</span> <span class="badge b-primary">${escAttr(l.bucket_id)}</span></td>
      <td class="tc nowrap"><span class="badge ${l.status_code === 200 ? 'b-ok' : 'b-err'}">${l.status_code}</span></td>
      <td class="tc nowrap">${Math.round(l.duration_ms)} ms</td>
      <td class="tc nowrap">${l.total_tokens || 0}</td>
      <td>${uaHtml}</td>
      <td class="muted">${escAttr(l.error_message || (l.has_payload ? '已留存' : '隐私隔离'))}</td>
    </tr>`;
    }).join('');
    document.getElementById('logsTable').innerHTML =
      '<thead><tr><th>时间</th><th>Key</th><th>协议 / 模型 / 桶</th><th class="tc">状态</th><th class="tc">耗时</th><th class="tc">Tokens</th><th>客户端 UA / IP</th><th>说明</th></tr></thead><tbody>' +
      (rows || '<tr><td colspan="8" class="muted tc">暂无调用记录</td></tr>') + '</tbody>';
  } catch (e) { toast(e.message); }
}
const DEFAULT_MAINT_MSG = '雲妈小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！';
const SETTINGS_KEYS = [
  'site_title', 'public_base_url', 'discord_client_id', 'discord_allowed_guild_ids',
  'discord_guild_name', 'discord_redirect_uri',
  'discord_auth_mode', 'global_save_payload', 'site_announcement',
  'gate_subtitle', 'discord_required_role_ids', 'discord_blocked_role_ids',
  'portal_activation_days', 'discord_reverify_hours',
  'site_maintenance_closed', 'site_maintenance_message',
];
function syncMaintSwitchUi() {
  const inp = document.getElementById('set_site_maintenance_closed');
  const sw = document.getElementById('set_site_maintenance_closed_sw');
  const badge = document.getElementById('maintStatusBadge');
  const card = document.getElementById('maintSettingCard');
  const closed = inp && String(inp.value) === '1';
  if (sw) sw.setAttribute('aria-checked', closed ? 'true' : 'false');
  if (badge) {
    badge.className = 'badge ' + (closed ? 'b-warn' : 'b-ok');
    badge.textContent = closed ? '技术性闭站中' : '正常营业';
  }
  if (card) card.classList.toggle('is-closed', closed);
}
function toggleMaintClosedSwitch() {
  const inp = document.getElementById('set_site_maintenance_closed');
  if (!inp) return;
  inp.value = String(inp.value) === '1' ? '0' : '1';
  syncMaintSwitchUi();
}
async function loadSettingsTab() {
  try {
    const s = await api('/__zy/admin/settings');
    for (const k of SETTINGS_KEYS) {
      const el = document.getElementById('set_' + k);
      if (el && s[k] !== undefined) el.value = s[k];
    }
    const msgEl = document.getElementById('set_site_maintenance_message');
    if (msgEl && !String(msgEl.value || '').trim()) msgEl.value = DEFAULT_MAINT_MSG;
    syncMaintSwitchUi();
  } catch (e) { toast(e.message); }
}
async function saveSettings() {
  const payload = {};
  for (const k of SETTINGS_KEYS) {
    const el = document.getElementById('set_' + k);
    if (el) payload[k] = el.value;
  }
  const sec = document.getElementById('set_discord_client_secret').value.trim();
  if (sec) payload.discord_client_secret = sec;
  try {
    await api('/__zy/admin/settings', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
    });
    toast('设置已保存');
    document.getElementById('set_discord_client_secret').value = '';
  } catch (e) { toast(e.message); }
}
async function loadCompLog() {
  const c = document.getElementById('logCompSel').value;
  const nodeSel = document.getElementById('logNodeSel');
  const node = nodeSel ? nodeSel.value : '';
  let url = `/__zy/admin/ops/logs?component=${encodeURIComponent(c)}&lines=120`;
  if (node) url += `&node=${encodeURIComponent(node)}`;
  try {
    const r = await api(url);
    document.getElementById('compLogBox').textContent = r.content || '';
  } catch (e) { toast(e.message); }
}
async function restartComp() {
  const c = document.getElementById('logCompSel').value;
  const nodeSel = document.getElementById('logNodeSel');
  const node = nodeSel ? nodeSel.value : '';
  const cur = window._ADM_CUR_NODE || '';
  const remote = node && node !== cur;
  const msg = remote
    ? `确认请求 ${node} 节点重启 ${c}？\n（需后端支持跨节点重启；不支持时只会重启当前节点）`
    : `确认重启${cur ? ' ' + cur + ' 节点的' : ''} ${c}？`;
  if (!confirm(msg)) return;
  const body = { component: c };
  if (node) body.node = node;
  try {
    const r = await api('/__zy/admin/ops/restart', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
    });
    toast(r.message);
  } catch (e) { toast(e.message); }
}
initCsrf().then(() => {
  const qs = new URLSearchParams(location.search);
  const tab = qs.get('tab');
  const bound = qs.get('discord_bound') === '1';
  const err = qs.get('error');
  if (tab || bound || err) {
    try { history.replaceState({}, '', location.pathname + location.hash); } catch (e) {}
  }
  let target = tab ? (ADM_LEGACY_TABS[tab] || tab) : '';
  if (bound || target === 'admin-security') target = 'admin-security';
  if (target && target !== 'accounts' && ADM_TABS.includes(target) && document.getElementById('tab-' + target)) showTab(target);
  else loadAccountsTab();
  if (bound) toast('管理员 Discord 已成功绑定');
  else if (err) toast('操作未完成：' + err);
});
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
