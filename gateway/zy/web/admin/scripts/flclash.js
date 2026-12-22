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

