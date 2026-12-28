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
/* 面板布局同步专用传输：只附带并按需刷新 CSRF，原样返回 Response；后台静默请求绝不唤起二次验证弹窗 */
async function admLayoutTransport(url, init, _csrfRetried = false) {
  const headers = Object.assign({}, init && init.headers);
  const tok = readCsrfCookie() || CSRF;
  if (tok) headers['X-CSRF-Token'] = tok;
  const r = await fetch(url, Object.assign({}, init, { headers }));
  /* 读取副本判断失败原因，保证返回的响应体仍可由调用方解析 */
  if (!_csrfRetried && r.status === 403 && isCsrfFailure(r.status, await r.clone().text())) {
    await initCsrf();
    return admLayoutTransport(url, init, true);
  }
  return r;
}
if (window.ZyLayoutPrefs) window.ZyLayoutPrefs.setTransport('admin', (url, init) => admLayoutTransport(url, init));
/* 静默对齐云端面板布局；单飞去重与 5 秒节流由 ZyLayoutPrefs.pull 统一负责 */
function pullAdminLayout() {
  if (window.ZyLayoutPrefs) window.ZyLayoutPrefs.pull('admin');
}
/* 切回窗口时两个事件常接连触发，共用同一节流入口，只会发出一次请求 */
function pullAdminLayoutIfVisible() {
  if (!document.hidden) pullAdminLayout();
}
window.addEventListener('focus', pullAdminLayoutIfVisible);
document.addEventListener('visibilitychange', pullAdminLayoutIfVisible);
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
  if (wasOpen) ADM_TREE_CTRL.resetIdle();
}
/* 只关闭最上层弹窗；无弹窗时的菜单收起由 createZyTreeMenu 自行处理 */
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    const open = Array.from(document.querySelectorAll('.modal-bg.open'));
    const top = open[open.length - 1];
    if (!top) return;
    if (top.id === 'modalStepUp') cancelStepUp();
    else if (top.id === 'modalAdmReason' && typeof admReasonDone === 'function') admReasonDone(false);
    else closeModal(top.id);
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

function clearFlPollTimer() {
  if (window._FL_STATE.pollTimer) {
    clearInterval(window._FL_STATE.pollTimer);
    window._FL_STATE.pollTimer = null;
  }
}
/* 离开页面时停表并作废在途请求；启动轮询只重置定时器，否则会误丢刚发出的首屏请求 */
function stopFlPoll() {
  clearFlPollTimer();
  if (typeof bumpFlPollSeq === 'function') bumpFlPollSeq();
}
let MON_POLL = null;
function clearMonitorPollTimer() {
  if (MON_POLL) { clearInterval(MON_POLL); MON_POLL = null; }
}
function stopMonitorPoll() {
  clearMonitorPollTimer();
  /* 从未发起过监控请求时无可作废；保持序号为 0，避免普通切页误关启动预取 */
  if (typeof bumpMonitorPollSeq === 'function' && !(typeof getMonitorPollSeq === 'function' && getMonitorPollSeq() === 0)) bumpMonitorPollSeq();
}
function startMonitorPoll() {
  clearMonitorPollTimer();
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
  clearFlPollTimer();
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
  accounts: { refresh: () => loadAccountsTab(), save: () => (typeof saveAccountsTab === 'function' ? saveAccountsTab() : undefined) },
  keys: { refresh: () => loadKeysTab(), save: null },
  quotas: { refresh: () => loadModelsTab(true), save: () => saveLotteryConfig() },
  settings: { refresh: () => loadSettingsTab(), save: () => saveSettings() },
  mihomo: { refresh: () => loadMihomoTab(false), save: () => saveFcStickyPolicy(false) },
  monitor: { refresh: () => loadMonitorTab(), save: null },
  logs: { refresh: () => loadLogsTab(), save: null },
  audit: { refresh: () => loadAuditActiveView(), save: null },
  'admin-security': { refresh: () => loadAdminAuthConfig(), save: null },
};
const ADM_GLOBAL_BTNS = { refresh: ['admTreeRefreshBtn'], save: ['admTreeSaveBtn'] };
let ADM_ACTIVE_TAB = 'accounts';
let ADM_GLOBAL_BUSY = false;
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
  ADM_TREE_CTRL.syncOps();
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
function showTab(name) {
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
  document.getElementById('tab-' + name).classList.add('active');
  if (typeof window.syncZyPanelDeck === 'function') window.syncZyPanelDeck({ surface: 'admin', closeMenus: true, clearTemp: Boolean(isTabSwitch) });
  pullAdminLayout();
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
  // 须在当前页标识更新之后同步，否则菜单仍会高亮上一页
  if (ADM_TREE_CTRL && typeof ADM_TREE_CTRL.syncActive === 'function') ADM_TREE_CTRL.syncActive();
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
  if (typeof syncAuditActionBars === 'function') syncAuditActionBars();
  loadAuditActiveView();
}
function openPreBlacklistView() {
  showTab('audit');
  setAuditView('pre_blacklist');
}

/* ---------- Tree menu ---------- */
const ADM_TAB_TITLES = {
  accounts: '账号蓄池', keys: '用户管理', quotas: '模型配额', settings: '站点设置', mihomo: 'FLClash',
  monitor: 'VPS监控', logs: '调用日志', audit: '用户审计', 'admin-security': '管理员后台',
};
/* 页面图标的唯一来源：24×24 单色线性 SVG 的内部路径 */
const ADM_TAB_ICONS = {
  accounts: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
  keys: '<circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6"/><path d="m15.5 7.5 3 3L22 7l-3-3"/>',
  quotas: '<rect x="4" y="4" width="16" height="16" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 2v2M15 2v2M9 20v2M15 20v2M20 9h2M20 14h2M2 9h2M2 14h2"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1 7 17M17 7l2.1-2.1"/>',
  mihomo: '<circle cx="12" cy="12" r="10"/><path d="M2 12h20"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/>',
  monitor: '<path d="M3 3v18h18"/><path d="m19 9-5 5-4-4-3 3"/>',
  logs: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M16 13H8M16 17H8M10 9H8"/>',
  audit: '<rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 4V3h6v1"/><path d="m9 13 2 2 4-4"/>',
  'admin-security': '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><rect x="9" y="10.5" width="6" height="5" rx="1"/><path d="M10.5 10.5V9a1.5 1.5 0 0 1 3 0v1.5"/>',
};
function admNavIcon(tab) {
  return ADM_TAB_ICONS[tab] || '<circle cx="12" cy="12" r="8"/>';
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
        id: 'grp-center', label: '中心', icon: '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="11" r="2"/><path d="M6 16a3 3 0 0 1 6 0M15 10h3M15 14h3"/>',
        // 『中心』全局唯一，仅挂载在已解锁的最高权限终端下
        enabled: window.resolveZyCenterOwner(['user', 'admin']) === 'admin',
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
function admMobGo(name) {
  showTab(name);
  try { window.scrollTo({ top: 0, behavior: 'smooth' }); } catch (e) { window.scrollTo(0, 0); }
}
/* 任一配置页存在未保存的修改；各页脚本自行提供检测，FLClash 粘性策略直接读取其脏标记 */
function admHasUnsavedChanges() {
  if (typeof window.accountsHasUnsavedChanges === 'function' && window.accountsHasUnsavedChanges()) return true;
  if (typeof window.quotasHasUnsavedChanges === 'function' && window.quotasHasUnsavedChanges()) return true;
  if (typeof window.settingsHasUnsavedChanges === 'function' && window.settingsHasUnsavedChanges()) return true;
  return Boolean((window._FC_STICKY && window._FC_STICKY.autoDirty)
    || (document.getElementById('fcStickyRegion')?.dataset.dirty === '1')
    || (document.getElementById('fcStickyNodeSel')?.dataset.dirty === '1')
    || (document.getElementById('fcStickyNode')?.dataset.dirty === '1'));
}
/* 桥接票据为一次性短时凭证：请求进行中忽略重复触发 */
let ADM_PORTAL_BRIDGING = false;
window.openPortalBridge = async function openPortalBridge(btn) {
  if (ADM_PORTAL_BRIDGING) return;
  if (admHasUnsavedChanges()) {
    if (!confirm('当前页面有未保存的配置修改，确认继续打开小锅饭门户吗？')) return;
  }
  ADM_PORTAL_BRIDGING = true;
  // 新标签页须在点击的同步调用栈内预开，等票据返回后再开会被浏览器拦截
  let win = null;
  if (window.innerWidth > 820) {
    try {
      win = window.open('about:blank', '_blank');
      if (win) win.opener = null;
    } catch {}
  }
  if (btn) {
    btn.classList.add('is-busy');
    btn.setAttribute('aria-busy', 'true');
  }
  try {
    const r = await api('/__zy/admin/portal-bridge', { method: 'POST' });
    const bridgeUrl = String((r && r.bridge_url) || '');
    if (!bridgeUrl || /[\\\u0000-\u001f]/.test(bridgeUrl) || !/^(\/(?!\/)|https?:\/\/)/.test(bridgeUrl)) {
      throw new Error('打开门户失败');
    }
    if (win && !win.closed) win.location.replace(bridgeUrl);
    else window.location.href = bridgeUrl;
  } catch (e) {
    if (win && !win.closed) try { win.close(); } catch {}
    if (e && (e.status === 400 || /绑定/.test(e.message || ''))) {
      toast(e.message || '请先在「个人」页面绑定管理员 Discord 账号');
      showTab('admin-security');
    } else {
      toast((e && e.message) || '打开门户失败');
    }
  } finally {
    ADM_PORTAL_BRIDGING = false;
    if (btn) {
      btn.classList.remove('is-busy');
      btn.removeAttribute('aria-busy');
    }
  }
};
const ADM_TREE_CTRL = window.createZyTreeMenu({
  menu: 'admTreeMenu',
  stack: 'admTreeStack',
  base: 'admTreeBaseBtn',
  nodes: ADM_TREE_SCHEMA,
  surface: 'admin',
  surfaceBreakpoint: 820,
  pinScope: () => 'admin:global',
  getActiveTab: () => ADM_ACTIVE_TAB,
  onSelect: n => admMobGo(n.tab),
  onAction: (n, btn) => n.action === 'portal-bridge' ? openPortalBridge(btn) : null,
  onRefresh: () => admGlobalRefresh(),
  onSave: () => admGlobalSave(),
  canSave: () => typeof (ADM_GLOBAL_ACTIONS[ADM_ACTIVE_TAB] || {}).save === 'function',
  isBusy: () => ADM_GLOBAL_BUSY,
  opIds: { refresh: 'admTreeRefreshBtn', save: 'admTreeSaveBtn', back: 'admTreeBackBtn' },
  getIcon: n => n.tab ? admNavIcon(n.tab) : '',
  getTitle: n => (n.tab && ADM_TAB_TITLES[n.tab]) || n.label,
});
if (typeof window.initZyPanelDeck === 'function') window.initZyPanelDeck();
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
    dot.className = 'peer-dot adm-peer-dot ' + (alerting ? dotCls : 'hidden');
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
/* 启动预取仅用于点亮集群角标：监控页已发起过请求则让位，回包期间序号变化也丢弃 */
setTimeout(() => {
  if (typeof getMonitorPollSeq === 'function' && getMonitorPollSeq() > 0) return;
  const seq = typeof getMonitorPollSeq === 'function' ? getMonitorPollSeq() : 0;
  api('/__zy/admin/overview')
    .then(d => {
      if ((typeof getMonitorPollSeq === 'function' ? getMonitorPollSeq() : 0) !== seq) return;
      renderPeerCluster(d && d.peer_sync, d && d.peer_remote_status);
    })
    .catch(() => {});
}, 1500);

/* ==================== Admin 2FA, Passkey & Step-up ==================== */
let STEPUP_UNTIL = 0;
let ADMIN_AUTH = null;
/* 每次打开弹窗生成唯一等待对象；异步回调须核对仍属本轮，才能改动弹窗或结束等待 */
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
  ['stepUpTotpBtn', 'stepUpPkBtn'].forEach(id => { const b = document.getElementById(id); if (b) b.disabled = false; });
  setStepUpMsg(hasTotp || hasPk ? '' : '当前浏览器不支持可用的验证方式', hasTotp || hasPk ? '' : 'err');
  let resolveFn;
  const promise = new Promise(res => { resolveFn = res; });
  const pending = { token: {}, promise, resolve: resolveFn };
  _stepUpPending = pending;
  openModal('modalStepUp');
  if (hasTotp) setTimeout(() => { const c = document.getElementById('stepUpCode'); if (c) c.focus(); }, 80);
  return promise;
}
function finishStepUp(ok, validUntil, expectedPending) {
  if (expectedPending && _stepUpPending !== expectedPending) return;
  if (ok) noteStepUpUntil(validUntil || (Date.now() / 1000 + 300));
  closeModal('modalStepUp');
  const p = _stepUpPending;
  _stepUpPending = null;
  if (p) p.resolve(Boolean(ok));
  if (ok && ADMIN_AUTH) renderAdminAuth(ADMIN_AUTH);
}
function cancelStepUp() { finishStepUp(false); }
let _stepUpTotpOwner = null;
let _stepUpPkOwner = null;
async function submitStepUpTotp() {
  const pending = _stepUpPending;
  if (!pending) return;
  const code = String(document.getElementById('stepUpCode').value || '').replace(/[^0-9]/g, '');
  if (code.length !== 6) { setStepUpMsg('请输入 6 位验证码', 'err'); return; }
  if (_stepUpTotpOwner === pending) return;
  _stepUpTotpOwner = pending;
  const btn = document.getElementById('stepUpTotpBtn');
  btn.disabled = true;
  setStepUpMsg('验证中...');
  try {
    const j = await zyRawPost('/__zy/admin/auth/stepup/totp', { code });
    if (_stepUpPending !== pending) return;
    setStepUpMsg('验证通过', 'ok');
    finishStepUp(true, j.stepup_valid_until || j.valid_until, pending);
  } catch (e) {
    if (_stepUpPending !== pending) return;
    setStepUpMsg(e.message || '验证码错误或已过期', 'err');
    document.getElementById('stepUpCode').value = '';
  } finally {
    if (_stepUpTotpOwner === pending) _stepUpTotpOwner = null;
    if (_stepUpPending === pending) btn.disabled = false;
  }
}
async function stepUpPasskey() {
  const pending = _stepUpPending;
  if (!pending) return;
  if (!window.PublicKeyCredential || !navigator.credentials) { setStepUpMsg('当前浏览器不支持 Passkey', 'err'); return; }
  if (_stepUpPkOwner === pending) return;
  _stepUpPkOwner = pending;
  const btn = document.getElementById('stepUpPkBtn');
  btn.disabled = true;
  setStepUpMsg('请在设备上完成刷脸 / 指纹验证...');
  try {
    const o = zyPkOptions(await zyRawPost('/__zy/admin/auth/stepup/passkey/options', {}));
    if (_stepUpPending !== pending) return;
    const publicKey = Object.assign({}, o, { challenge: zyB64uToBuf(o.challenge) });
    if (Array.isArray(o.allowCredentials)) publicKey.allowCredentials = o.allowCredentials.map(c => Object.assign({}, c, { id: zyB64uToBuf(c.id) }));
    const cred = await navigator.credentials.get({ publicKey });
    if (_stepUpPending !== pending) return;
    if (!cred) throw new Error('未获取到 Passkey 凭据');
    const j = await zyRawPost('/__zy/admin/auth/stepup/passkey/verify', { credential: zyAssertionJson(cred) });
    if (_stepUpPending !== pending) return;
    setStepUpMsg('验证通过', 'ok');
    finishStepUp(true, j.stepup_valid_until || j.valid_until, pending);
  } catch (e) {
    if (_stepUpPending !== pending) return;
    setStepUpMsg(e && e.name === 'NotAllowedError' ? '已取消 Passkey 验证或操作超时' : (e.message || 'Passkey 验证失败'), 'err');
  } finally {
    if (_stepUpPkOwner === pending) _stepUpPkOwner = null;
    if (_stepUpPending === pending) btn.disabled = false;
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
  if (window.ZyLayoutPrefs) window.ZyLayoutPrefs.abortPending('admin');
  await api('/__gateway/logout', { method: 'POST' });
  window.location.href = '/login';
}
