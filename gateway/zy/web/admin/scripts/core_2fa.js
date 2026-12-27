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
  if (!r.ok) {
    const err = new Error((data && (data.detail || data.message || (data.error && data.error.message) || data.error)) || `HTTP ${r.status}`);
    err.status = r.status;
    throw err;
  }
  return data;
}
function toast(msg) {
  const el = document.getElementById('toast');
  const clean = typeof admScrubText === 'function' ? admScrubText(msg) : String(msg ?? '').replace(/(^|[^\d])\d{15,22}(?!\d)/g, '$1***');
  el.textContent = clean; el.classList.add('show');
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
/* 关闭即清空的敏感输入，避免成员标识或原因残留在隐藏弹窗 */
const MODAL_SENSITIVE_INPUTS = { modalGrantDirect: 'gdDiscordId', modalBanReason: 'banReasonInput', modalAdmReason: 'admReasonInput' };
function closeModal(id) {
  const bg = document.getElementById(id);
  const wasOpen = Boolean(bg && bg.classList.contains('open'));
  if (bg) bg.classList.remove('open');
  const input = MODAL_SENSITIVE_INPUTS[id] ? document.getElementById(MODAL_SENSITIVE_INPUTS[id]) : null;
  if (input) input.value = '';
  syncModalScrollLock();
  if (wasOpen) admTreeIdleReset();
}
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    const open = Array.from(document.querySelectorAll('.modal-bg.open'));
    const top = open[open.length - 1];
    if (top) {
      if (top.id === 'modalStepUp') cancelStepUp();
      else if (top.id === 'modalAdmReason' && typeof admReasonDone === 'function') admReasonDone(false);
      else closeModal(top.id);
    } else {
      toggleAdmAppear(false);
      admTreeCollapse();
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
    loadMihomoTab(true);
  }, 2500);
}

/* ---------- Global refresh / save router ---------- */
/* 用户审计当前子视图：'appeals' | 'penalty' | 'pre_blacklist' */
let AUDIT_ACTIVE_VIEW = 'appeals';
function loadAuditActiveView() {
  if (AUDIT_ACTIVE_VIEW === 'pre_blacklist') return loadPreBlacklist();
  if (AUDIT_ACTIVE_VIEW === 'penalty') return loadPenaltiesList();
  return loadAppealsList();
}
const ADM_GLOBAL_ACTIONS = {
  accounts: { refresh: () => loadAccountsTab(), save: () => savePoolCapacity() },
  keys: { refresh: () => loadKeysTab(), save: null },
  quotas: { refresh: () => loadModelsTab(true), save: () => saveLotteryConfig() },
  settings: { refresh: () => loadSettingsTab(), save: () => saveSettings() },
  mihomo: { refresh: () => loadMihomoTab(false), save: () => saveFcStickyPolicy(false) },
  monitor: { refresh: () => loadMonitorTab(), save: null },
  logs: { refresh: () => loadLogsTab(), save: null },
  audit: { refresh: () => loadAuditActiveView(), save: null },
  'admin-security': { refresh: () => loadAdminAuthConfig(), save: null },
};
const ADM_GLOBAL_BTNS = { refresh: ['admGlobalRefreshBtn', 'admTreeRefreshBtn'], save: ['admGlobalSaveBtn', 'admTreeSaveBtn'] };
let ADM_ACTIVE_TAB = 'accounts';
let ADM_GLOBAL_BUSY = false;
function admToggleGlobalActions(button) {
  button.setAttribute('aria-expanded', button.getAttribute('aria-expanded') !== 'true' ? 'true' : 'false');
}
function admGlobalBtns(kind) {
  return ADM_GLOBAL_BTNS[kind].map(id => document.getElementById(id)).filter(Boolean);
}
function admSyncGlobalActions(tabName) {
  if (tabName && ADM_GLOBAL_ACTIONS[tabName]) ADM_ACTIVE_TAB = tabName;
  const route = ADM_GLOBAL_ACTIONS[ADM_ACTIVE_TAB] || {};
  const canSave = typeof route.save === 'function';
  for (const kind of Object.keys(ADM_GLOBAL_BTNS)) {
    for (const b of admGlobalBtns(kind)) {
      b.disabled = ADM_GLOBAL_BUSY || (kind === 'save' && !canSave);
      b.setAttribute('aria-disabled', String(b.disabled));
      b.setAttribute('aria-busy', String(ADM_GLOBAL_BUSY));
      b.classList.toggle('is-busy', ADM_GLOBAL_BUSY);
      if (kind === 'save') b.title = canSave ? '保存当前页配置' : '当前页无需保存';
    }
  }
}
async function admRunGlobalAction(kind) {
  if (ADM_GLOBAL_BUSY) return;
  const tab = ADM_ACTIVE_TAB;
  const fn = (ADM_GLOBAL_ACTIONS[tab] || {})[kind];
  if (typeof fn !== 'function') return;
  ADM_GLOBAL_BUSY = true;
  try {
    admSyncGlobalActions();
    await fn();
  } catch (e) {
    if (typeof toast === 'function') toast((kind === 'save' ? '保存失败: ' : '刷新失败: ') + ((e && e.message) || e));
  } finally {
    ADM_GLOBAL_BUSY = false;
    admSyncGlobalActions();
  }
}
function admGlobalRefresh() { return admRunGlobalAction('refresh'); }
function admGlobalSave() { return admRunGlobalAction('save'); }

const ADM_TABS = ['accounts', 'keys', 'quotas', 'settings', 'mihomo', 'monitor', 'logs', 'audit', 'admin-security'];
const ADM_LEGACY_TABS = { models: 'quotas', security: 'audit', ops: 'monitor' };
const ADM_TAB_LOADED = new Map();
/* 清空未提交的敏感草稿，避免明文 ID 残留在隐藏面板 */
const ADM_AUDIT_DRAFT_IDS = ['preBlacklistTargetsInput', 'preBlacklistReasonInput'];
const ADM_SENSITIVE_DRAFT_IDS = ['aasDiscordId', ...ADM_AUDIT_DRAFT_IDS, 'gdDiscordId'];
function admClearDrafts(ids) {
  ids.forEach(id => {
    const el = document.getElementById(id);
    if (el) el.value = '';
  });
}
/* 离开时清空含 15-22 位数字 ID 的搜索条件，普通关键词保留 */
const ADM_NUMERIC_ID_RE = /\d{15,22}/;
/* 输入框与已生效的查询分别判断：输入框只在自身含数字 ID 时清空；任一命中都取消待触发回调并重置查询 */
function admResetNumericSearch(inputId, query, reset) {
  const input = document.getElementById(inputId);
  const inputHit = ADM_NUMERIC_ID_RE.test((input && input.value) || '');
  if (!inputHit && !ADM_NUMERIC_ID_RE.test(query || '')) return;
  if (inputHit) input.value = '';
  reset();
}
/* 配额页含未保存的排班草稿，切回时只重载抽奖明细，不整页回填 */
let ADM_LOT_ITEMS_STALE = false;
function admClearNumericSearchFilters(leavingTab, leavingSubView) {
  if (leavingTab || leavingSubView) {
    const preBl = typeof PRE_BL === 'undefined' ? null : PRE_BL;
    admResetNumericSearch('preBlacklistSearchInput', preBl && preBl.q, () => {
      if (!preBl) return;
      preBl.q = '';
      // 同步重绘，避免切回时搜索框已空而表格仍是旧筛选结果
      if (preBl.loaded) renderPreBlacklistTable();
    });
    const pen = typeof SEC_PEN === 'undefined' ? null : SEC_PEN;
    admResetNumericSearch('penSearchInput', pen && pen.q, () => {
      if (typeof onPenSearchInput === 'function' && typeof onPenSearchInput.cancel === 'function') onPenSearchInput.cancel();
      if (pen) {
        pen.q = '';
        pen.page = 1;
        pen.sel.clear();
      }
      // 子视图切换本身会重新加载；跨标签页离开时需标记下次进入重载
      if (leavingTab) ADM_TAB_LOADED.delete('audit');
    });
    const appeal = typeof APPEAL === 'undefined' ? null : APPEAL;
    admResetNumericSearch('appealSearchInput', appeal && appeal.q, () => {
      if (typeof onAppealSearchInput === 'function' && typeof onAppealSearchInput.cancel === 'function') onAppealSearchInput.cancel();
      if (appeal) {
        appeal.q = '';
        appeal.page = 1;
        appeal.sel.clear();
      }
      if (leavingTab) ADM_TAB_LOADED.delete('audit');
    });
  }
  if (leavingTab) {
    const logs = typeof LOGS_STATE === 'undefined' ? null : LOGS_STATE;
    admResetNumericSearch('logsFilterMember', logs && logs.member, () => {
      if (logs) {
        clearTimeout(logs.memberTimer);
        logs.memberTimer = null;
        logs.member = '';
      }
      // 下次进入日志页时按已清空的条件重新加载
      ADM_TAB_LOADED.delete('logs');
    });
    const du = typeof DU_STATE === 'undefined' ? null : DU_STATE;
    admResetNumericSearch('duSearchInput', du && du.q, () => {
      if (typeof _duSearchTimer !== 'undefined') {
        clearTimeout(_duSearchTimer);
        _duSearchTimer = null;
      }
      if (du) {
        du.q = '';
        du.page = 1;
      }
      if (typeof duSelectedIds !== 'undefined') duSelectedIds.clear();
      ADM_TAB_LOADED.delete('keys');
    });
    const lot = typeof LOT_ITEMS === 'undefined' ? null : LOT_ITEMS;
    admResetNumericSearch('lotItemsSearch', lot && lot.q, () => {
      if (typeof _lotItemsSearchTimer !== 'undefined') {
        clearTimeout(_lotItemsSearchTimer);
        _lotItemsSearchTimer = null;
      }
      if (lot) {
        lot.q = '';
        lot.page = 1;
        lot.sel.clear();
      }
      ADM_LOT_ITEMS_STALE = true;
    });
  }
}
function showTab(name, btn) {
  name = ADM_LEGACY_TABS[name] || name;
  if (!ADM_TABS.includes(name) || !document.getElementById('tab-' + name)) name = 'accounts';
  const isTabSwitch = ADM_ACTIVE_TAB && name !== ADM_ACTIVE_TAB;
  if (isTabSwitch) {
    admClearDrafts(ADM_SENSITIVE_DRAFT_IDS);
    admClearNumericSearchFilters(true, false);
  }
  stopFlPoll();
  stopMonitorPoll();
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.nav-btn').forEach(b => b.classList.remove('active'));
  document.getElementById('tab-' + name).classList.add('active');
  const navBtn = btn || document.getElementById('nav-' + name);
  if (navBtn) navBtn.classList.add('active');
  // 首次进入才回填表单，切回时保留非敏感草稿。手动刷新仍走全局路由。
  if (!ADM_TAB_LOADED.has(name)) {
    ADM_TAB_LOADED.set(name, true);
    if (name === 'quotas') loadModelsTab();
    else ADM_GLOBAL_ACTIONS[name].refresh();
  } else if (name === 'quotas' && ADM_LOT_ITEMS_STALE) {
    loadLotteryItems(1);
  }
  if (name === 'quotas') ADM_LOT_ITEMS_STALE = false;
  if (name === 'mihomo') startFlPoll();
  if (name === 'monitor') startMonitorPoll();
  admSyncGlobalActions(name);
}
function setAuditView(view) {
  const targetView = view === 'penalty' || view === 'pre_blacklist' ? view : 'appeals';
  const isViewSwitch = targetView !== AUDIT_ACTIVE_VIEW;
  if (isViewSwitch) {
    admClearDrafts(ADM_AUDIT_DRAFT_IDS);
    admClearNumericSearchFilters(false, true);
  }
  AUDIT_ACTIVE_VIEW = targetView;
  [
    ['appeals', 'auditSegAppeals', 'auditAppealsView'],
    ['penalty', 'auditSegPenalty', 'auditPenaltyView'],
    ['pre_blacklist', 'auditSegPreBlacklist', 'auditPreBlacklistView'],
  ].forEach(([key, segId, viewId]) => {
    const on = key === AUDIT_ACTIVE_VIEW;
    const seg = document.getElementById(segId);
    const panel = document.getElementById(viewId);
    if (seg) { seg.classList.toggle('active', on); seg.setAttribute('aria-selected', on ? 'true' : 'false'); }
    if (panel) panel.classList.toggle('hidden', !on);
  });
  loadAuditActiveView();
}
function openPreBlacklistView() {
  showTab('audit', document.getElementById('nav-audit'));
  setAuditView('pre_blacklist');
}

/* ---------- Mobile tree menu ---------- */
const ADM_TAB_TITLES = {
  accounts: '账号蓄池', keys: '用户管理', quotas: '模型配额', settings: '站点设置', mihomo: 'FLClash',
  monitor: 'VPS监控', logs: '调用日志', audit: '用户审计', 'admin-security': '管理员后台',
};
function admReducedMotion() {
  try { return window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches; } catch (e) { return false; }
}
function admNavIcon(tab) {
  const svg = document.querySelector('#nav-' + tab + ' svg');
  return svg ? svg.innerHTML : '<circle cx="12" cy="12" r="8"/>';
}
/* 可插拔 N 级树：children 继续下钻，tab 为页面叶节点，action 为终端动作，enabled: false 的节点不渲染 */
const ADM_TREE_SCHEMA = [
  {
    id: 'term-user', label: '用户', kind: 'terminal', action: 'portal-bridge',
    icon: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
  },
  {
    id: 'term-contrib', label: '贡献', kind: 'terminal', enabled: false,
    icon: '<path d="M12 20s-8-4.8-8-10.4A4.4 4.4 0 0 1 12 7a4.4 4.4 0 0 1 8 2.6C20 15.2 12 20 12 20z"/>',
  },
  {
    id: 'term-admin', label: '管理', kind: 'terminal',
    icon: '<path d="M4 7h9M19 7h1M4 17h1M11 17h9"/><circle cx="16" cy="7" r="3"/><circle cx="8" cy="17" r="3"/>',
    children: [
      {
        id: 'grp-core', label: '核心', icon: '<path d="m12 3 9 5-9 5-9-5z"/><path d="m3 13 9 5 9-5"/>',
        children: [
          { id: 'leaf-accounts', label: '号池', tab: 'accounts' },
          { id: 'leaf-keys', label: '用户', tab: 'keys' },
          { id: 'leaf-quotas', label: '配额', tab: 'quotas' },
        ],
      },
      {
        id: 'grp-net', label: '网络',
        icon: '<circle cx="12" cy="5" r="2.5"/><circle cx="5" cy="19" r="2.5"/><circle cx="19" cy="19" r="2.5"/><path d="M12 7.5V13M12 13l-5.4 3.9M12 13l5.4 3.9"/>',
        children: [
          { id: 'leaf-mihomo', label: 'FLC', tab: 'mihomo' },
          { id: 'leaf-monitor', label: 'VPS', tab: 'monitor' },
        ],
      },
      {
        id: 'grp-record', label: '记录', icon: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>',
        children: [
          { id: 'leaf-logs', label: '日志', tab: 'logs' },
          { id: 'leaf-audit', label: '审计', tab: 'audit' },
        ],
      },
      {
        id: 'grp-site', label: '站点', icon: '<path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V21h14V9.5"/><path d="M10 21v-6h4v6"/>',
        children: [{ id: 'leaf-settings', label: '站点', tab: 'settings' }],
      },
      {
        id: 'grp-me', label: '个人', icon: '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="11" r="2"/><path d="M6 16a3 3 0 0 1 6 0M15 10h3M15 14h3"/>',
        children: [{ id: 'leaf-admin-security', label: '个人', tab: 'admin-security' }],
      },
    ],
  },
];
const ADM_TREE_ICONS = {
  ops: '<path d="M4 6h16M4 12h16M4 18h16"/>',
  refresh: '<path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/>',
  save: '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/>',
  back: '<path d="M20 12H4M10 6l-6 6 6 6"/>',
};
const ADM_TREE_IDLE_MS = 4500;
/* menuPath 只描述菜单浏览位置，与当前业务页 ADM_ACTIVE_TAB 互不影响；gen 递增后，旧动画定时器全部作废 */
const ADM_TREE = { open: false, ops: false, menuPath: [], gen: 0, idleTimer: 0, bridging: false };
function admTreeEl(id) { return document.getElementById(id); }
function admTreeKids(node) {
  return ((node ? node.children : ADM_TREE_SCHEMA) || []).filter(n => n.enabled !== false);
}
/* 只有一个可用终端时锁定在该终端内，不开放第 0 层 */
function admTreeMinDepth() { return admTreeKids(null).length <= 1 ? 1 : 0; }
function admTreeNodeAt(path) {
  return path.reduce((node, id) => admTreeKids(node).find(n => n.id === id) || node, null);
}
function admTreePathTo(tab, node = null, trail = []) {
  for (const n of admTreeKids(node)) {
    if (n.tab === tab) return trail;
    const hit = n.children ? admTreePathTo(tab, n, [...trail, n.id]) : null;
    if (hit) return hit;
  }
  return null;
}
function admTreeHomePath() {
  return admTreePathTo(ADM_ACTIVE_TAB) || admTreeKids(null).slice(0, admTreeMinDepth()).map(n => n.id);
}
function admTreeSvg(inner) { return `<svg viewBox="0 0 24 24" aria-hidden="true">${inner}</svg>`; }
function admTreeNodeFace(node) {
  return `${admTreeSvg(node.icon || admNavIcon(node.tab))}<span>${node.label}</span>`;
}
function admTreeOpHtml(op, i, id, label, disabled) {
  return `<button type="button" role="menuitem" class="adm-tree-item icon-only" style="--i:${i}"${id ? ` id="${id}"` : ''} data-tree-op="${op}" aria-label="${label}" title="${label}" aria-disabled="${disabled}"${disabled ? ' disabled' : ''}>${admTreeSvg(ADM_TREE_ICONS[op])}</button>`;
}
/* DOM 自上而下排列；--i 从底部起算，保证自下而上错峰展开 */
function admTreeStackHtml() {
  if (ADM_TREE.ops) {
    const canSave = typeof (ADM_GLOBAL_ACTIONS[ADM_ACTIVE_TAB] || {}).save === 'function';
    return admTreeOpHtml('back', 2, 'admTreeBackBtn', '返回上一级', ADM_TREE.menuPath.length <= admTreeMinDepth())
      + admTreeOpHtml('save', 1, 'admTreeSaveBtn', '保存当前页', ADM_GLOBAL_BUSY || !canSave)
      + admTreeOpHtml('refresh', 0, 'admTreeRefreshBtn', '刷新当前页', ADM_GLOBAL_BUSY);
  }
  const kids = admTreeKids(admTreeNodeAt(ADM_TREE.menuPath));
  const activePath = admTreePathTo(ADM_ACTIVE_TAB) || [];
  return kids.map((n, i) => {
    const active = n.tab ? n.tab === ADM_ACTIVE_TAB : activePath.includes(n.id);
    const attrs = n.tab
      ? ` data-mtab="${n.tab}" title="${ADM_TAB_TITLES[n.tab] || n.label}"${active ? ' aria-current="page"' : ''}`
      : (n.children ? ' aria-haspopup="menu"' : '');
    return `<button type="button" role="menuitem" class="adm-tree-item${active ? ' active' : ''}" style="--i:${kids.length - i}" data-tree-node="${n.id}"${attrs}>${admTreeNodeFace(n)}</button>`;
  }).join('') + admTreeOpHtml('ops', 0, '', '页面操作与返回', false);
}
function admTreeBaseHtml() {
  const node = ADM_TREE.open ? admTreeNodeAt(ADM_TREE.menuPath) : null;
  let face = '<span class="cat-img adm-tree-cat cat-mirror" aria-hidden="true"></span>';
  if (ADM_TREE.open && ADM_TREE.ops) face = admTreeSvg(ADM_TREE_ICONS.ops);
  else if (node) face = admTreeNodeFace(node);
  return `<span class="adm-tree-face">${face}</span>`;
}
function admTreeSyncAria() {
  const base = admTreeEl('admTreeBaseBtn');
  const stack = admTreeEl('admTreeStack');
  // 栈内容即将被替换或隐藏，先把键盘焦点交还底座
  if (stack.contains(document.activeElement)) base.focus({ preventScroll: true });
  base.setAttribute('aria-expanded', String(ADM_TREE.open));
  base.setAttribute('aria-label', !ADM_TREE.open ? '打开导航菜单' : (ADM_TREE.ops ? '返回当前菜单' : '收起导航菜单'));
  stack.setAttribute('aria-hidden', String(!ADM_TREE.open));
}
/* 按当前状态重绘：旧节点淡出，picked 下滑落入底座，随后子项自下而上展开 */
function admTreeRender(picked) {
  const menu = admTreeEl('admTreeMenu');
  const base = admTreeEl('admTreeBaseBtn');
  const stack = admTreeEl('admTreeStack');
  const gen = ++ADM_TREE.gen;
  const wasOpen = menu.classList.contains('is-open');
  menu.classList.add('is-open');
  admTreeSyncAria();
  const commit = () => {
    if (gen !== ADM_TREE.gen) return;
    menu.classList.remove('is-dropping');
    base.innerHTML = admTreeBaseHtml();
    stack.innerHTML = admTreeStackHtml();
    stack.classList.add('entering');
    admSyncGlobalActions();
  };
  if (!wasOpen || !stack.children.length || admReducedMotion()) { commit(); return; }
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
function admTreeOpen() {
  toggleAdmAppear(false);
  ADM_TREE.open = true;
  ADM_TREE.ops = false;
  ADM_TREE.menuPath = admTreeHomePath();
  admTreeIdleReset();
  admTreeRender(null);
}
function admTreeCollapse() {
  if (!ADM_TREE.open) return;
  const stack = admTreeEl('admTreeStack');
  const gen = ++ADM_TREE.gen;
  ADM_TREE.open = false;
  ADM_TREE.ops = false;
  admTreeSyncAria();
  admTreeEl('admTreeMenu').classList.remove('is-open', 'is-dropping');
  admTreeEl('admTreeBaseBtn').innerHTML = admTreeBaseHtml();
  stack.classList.remove('entering');
  if (admReducedMotion()) {
    stack.innerHTML = '';
  } else {
    for (const el of stack.children) el.classList.add('leaving');
    setTimeout(() => { if (gen === ADM_TREE.gen) stack.innerHTML = ''; }, 170);
  }
  admTreeIdleReset();
}
/* 收起后闲置 4.5 秒贴边半隐；弹窗或外观面板打开期间不进入，关闭时由调用方重新计时 */
function admTreeIdleReset() {
  const menu = admTreeEl('admTreeMenu');
  if (!menu) return;
  clearTimeout(ADM_TREE.idleTimer);
  menu.classList.remove('is-peeking');
  if (ADM_TREE.open) return;
  ADM_TREE.idleTimer = setTimeout(() => {
    const pop = admTreeEl('admAppearPop');
    if (ADM_TREE.open || document.querySelector('.modal-bg.open') || (pop && !pop.classList.contains('hidden'))) return;
    menu.classList.add('is-peeking');
  }, ADM_TREE_IDLE_MS);
}
function admMobGo(name) {
  showTab(name, document.getElementById('nav-' + name));
  try { window.scrollTo({ top: 0, behavior: 'smooth' }); } catch (e) { window.scrollTo(0, 0); }
}
async function admTreeOpenPortal(btn) {
  if (ADM_TREE.bridging) return;
  ADM_TREE.bridging = true;
  btn.classList.add('is-busy');
  btn.setAttribute('aria-busy', 'true');
  try {
    const r = await api('/__zy/admin/portal-bridge', { method: 'POST' });
    if (!r || !/^(\/|https?:\/\/)/.test(String(r.bridge_url || ''))) throw new Error('门户地址无效，请稍后重试');
    admTreeCollapse();
    window.location.href = r.bridge_url;
  } catch (e) {
    const unbound = e.status === 400 || /绑定/.test(e.message || '');
    toast(e.message || '请先在「个人」页面绑定管理员 Discord 账号');
    admTreeCollapse();
    if (unbound) showTab('admin-security');
  } finally {
    ADM_TREE.bridging = false;
    btn.classList.remove('is-busy');
    btn.removeAttribute('aria-busy');
  }
}
function admTreeRunOp(op, btn) {
  if (op === 'ops') {
    ADM_TREE.ops = true;
    admTreeRender(btn);
  } else if (op === 'back') {
    if (ADM_TREE.menuPath.length <= admTreeMinDepth()) return;
    ADM_TREE.menuPath = ADM_TREE.menuPath.slice(0, -1);
    ADM_TREE.ops = false;
    admTreeRender(null);
  } else {
    admTreeCollapse();
    if (op === 'save') admGlobalSave();
    else admGlobalRefresh();
  }
}
function admTreeOnStackClick(e) {
  const btn = e.target.closest('.adm-tree-item');
  if (!btn || btn.disabled || !ADM_TREE.open || btn.matches('.leaving, .picked')) return;
  if (btn.dataset.treeOp) { admTreeRunOp(btn.dataset.treeOp, btn); return; }
  const node = admTreeKids(admTreeNodeAt(ADM_TREE.menuPath)).find(n => n.id === btn.dataset.treeNode);
  if (!node) return;
  if (node.action === 'portal-bridge') {
    admTreeOpenPortal(btn);
  } else if (node.children) {
    // 父级节点只展开下一层，绝不切换业务页
    ADM_TREE.menuPath = [...ADM_TREE.menuPath, node.id];
    admTreeRender(btn);
  } else if (node.tab) {
    admTreeCollapse();
    admMobGo(node.tab);
  }
}
function admTreeOnBaseClick() {
  if (!ADM_TREE.open) { admTreeOpen(); return; }
  if (!ADM_TREE.ops) { admTreeCollapse(); return; }
  ADM_TREE.ops = false;
  admTreeRender(null);
}
function admTreeOnArrow(e) {
  if (!ADM_TREE.open || (e.key !== 'ArrowUp' && e.key !== 'ArrowDown')) return;
  const stops = [...document.querySelectorAll('#admTreeStack .adm-tree-item:not(:disabled)'), admTreeEl('admTreeBaseBtn')];
  const at = stops.indexOf(document.activeElement);
  e.preventDefault();
  stops[(at + (e.key === 'ArrowUp' ? -1 : 1) + stops.length) % stops.length].focus({ preventScroll: true });
}
function toggleAdmAppear(force) {
  const pop = document.getElementById('admAppearPop');
  const btn = document.getElementById('admAppearBtn');
  if (!pop || !btn) return;
  const wasOpen = !pop.classList.contains('hidden');
  const open = typeof force === 'boolean' ? force : !wasOpen;
  pop.classList.toggle('hidden', !open);
  btn.classList.toggle('active', open);
  btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  if (wasOpen && !open) admTreeIdleReset();
}
/* 点击重绘会让 e.target 脱离文档，统一用 composedPath 判断是否点在组件外 */
function admDismissOutside(e) {
  const path = e.composedPath();
  if (!path.includes(document.getElementById('admAppearWrap'))) toggleAdmAppear(false);
  if (!path.includes(document.getElementById('admTreeMenu'))) admTreeCollapse();
}
document.addEventListener('pointerdown', admDismissOutside);
document.addEventListener('click', admDismissOutside);
(function initAdmTree() {
  const menu = admTreeEl('admTreeMenu');
  if (!menu) return;
  admTreeEl('admTreeBaseBtn').innerHTML = admTreeBaseHtml();
  admTreeEl('admTreeBaseBtn').addEventListener('click', admTreeOnBaseClick);
  admTreeEl('admTreeStack').addEventListener('click', admTreeOnStackClick);
  menu.addEventListener('keydown', admTreeOnArrow);
  admTreeIdleReset();
})();
admSyncGlobalActions('accounts');
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => admSyncGlobalActions());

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
  if (dot) {
    const alerting = dotCls === 'warn' || dotCls === 'err';
    dot.className = 'adm-peer-dot ' + (alerting ? dotCls : 'hidden');
    dot.title = '主备集群：' + health;
  }
  if (!body) return;
  const roleTxt = /^(primary|main|master)$/i.test(String(ps.role || '')) ? '主节点' : (ps.role ? '姊妹节点' : '单机');
  const peerId = ps.last_peer_node_id || ps.peer_url || '--';
  const primaryNode = ps.primary_node || ps.node_id || '本机';
  const standbyNode = [ps.node_id, ps.last_peer_node_id].find(x => x && x !== primaryNode) || peerId;
  const remoteTxt = peerRemoteLine(remote || ps.peer_remote_status);
  body.innerHTML = `
    <div class="peer-grid">
      <div class="peer-metric"><span class="k">当前主站</span><span class="v" title="${escAttr(primaryNode)}">${escAttr(primaryNode)}</span></div>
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

  const rawAdminUname = String(cfg.admin_discord_username || cfg.admin_username || '');
  /* 用户名字段若含 15-22 位数字 ID，则视为空，避免泄露 */
  const adminUname = /\d{15,22}/.test(rawAdminUname) ? '' : rawAdminUname;
  const adminHandle = adminUname ? (adminUname.startsWith('@') ? adminUname : '@' + adminUname) : '';
  const dEl = document.getElementById('aasDiscordStatus');
  if (dEl) {
    dEl.innerHTML = cfg.admin_discord_id
      ? `<span class="badge b-ok">已绑定</span> <b>${escAttr(adminHandle || '已绑定成员')}</b>`
      : '<span class="badge b-dim">未绑定</span> 绑定后可在登录页使用本人 Discord 一键验证进入后台。';
  }
  const dIn = document.getElementById('aasDiscordId');
  /* 禁止回填 18 位原始 admin_discord_id，仅展示 @username */
  if (dIn && document.activeElement !== dIn) {
    dIn.value = '';
    dIn.placeholder = adminHandle ? `已绑定 ${adminHandle}（留空保持，输入新 @username 修改）` : '输入 @username（兼容 Discord 数字 ID）';
  }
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
  document.getElementById('aasDiscordId').value = '';
  if (!id) { toast('请输入要绑定的目标成员（@username 或 Discord 数字 ID）'); return; }
  postAdminDiscord(id, '管理员 Discord 绑定已保存');
}
function unbindAdminDiscord() {
  if (!confirm('确认解绑管理员 Discord？解绑后将无法使用 Discord 通道登录后台。')) return;
  postAdminDiscord('', '已解绑管理员 Discord');
}

let ADMIN_TOTP_SECRET = '';
/* 仅接受纯 SVG 二维码：DOM 解析后按标签与属性白名单严格校验，任一不符即整体拒绝 */
const TOTP_QR_TAGS = new Set(['svg', 'rect', 'path', 'g']);
const TOTP_QR_ATTRS = new Set(['viewbox', 'xmlns', 'shape-rendering', 'width', 'height', 'fill', 'd', 'x', 'y']);
function isSafeTotpQrDoc(doc) {
  if (doc.querySelector('parsererror') || doc.documentElement.nodeName.toLowerCase() !== 'svg') return false;
  const all = [doc.documentElement, ...doc.querySelectorAll('*')];
  for (const el of all) {
    if (!TOTP_QR_TAGS.has(el.nodeName.toLowerCase())) return false;
    for (const attr of el.attributes) {
      if (!TOTP_QR_ATTRS.has(attr.name.toLowerCase()) || attr.value.toLowerCase().includes('javascript:')) return false;
    }
  }
  return true;
}
function renderSafeTotpQr(container, rawSvg) {
  container.innerHTML = '';
  if (typeof rawSvg !== 'string' || !rawSvg) {
    container.innerHTML = '<span class="aas-note">未返回二维码</span>';
    return;
  }
  const doc = new DOMParser().parseFromString(rawSvg, 'image/svg+xml');
  if (!isSafeTotpQrDoc(doc)) {
    container.innerHTML = '<span class="aas-note">未返回二维码</span>';
    return;
  }
  container.appendChild(document.importNode(doc.documentElement, true));
}
async function setupAdminTotp() {
  const btn = document.getElementById('aasTotpSetupBtn');
  btn.disabled = true;
  try {
    const j = await api('/__zy/admin/auth/totp/setup', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
    });
    ADMIN_TOTP_SECRET = j.secret || '';
    renderSafeTotpQr(document.getElementById('aasTotpQr'), j.qr_svg);
    document.getElementById('aasTotpSecret').textContent = ADMIN_TOTP_SECRET || '--';
    const link = document.getElementById('aasTotpUri');
    const otpUri = typeof j.otpauth_uri === 'string' && j.otpauth_uri.startsWith('otpauth://') ? j.otpauth_uri : '';
    link.href = otpUri || '#';
    link.classList.toggle('hidden', !otpUri);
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

