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
/* 号池水位看板：页面可见且停留在号池页时每 5 秒静默刷新；锁屏后自行停表 */
let ACC_POLL = null;
function accountsPollable() {
  const p = document.getElementById('tab-accounts');
  return !ADM_LOCKED && !(typeof ADM_LOGGING_OUT !== 'undefined' && ADM_LOGGING_OUT) && Boolean(p && p.classList.contains('active'));
}
function clearAccountsPollTimer() {
  if (ACC_POLL) { clearInterval(ACC_POLL); ACC_POLL = null; }
}
function stopAccountsPoll() {
  clearAccountsPollTimer();
  if (typeof bumpAccountsPollSeq === 'function') bumpAccountsPollSeq();
}
function startAccountsPoll() {
  clearAccountsPollTimer();
  if (!accountsPollable()) return;
  ACC_POLL = setInterval(() => {
    if (!accountsPollable()) { stopAccountsPoll(); return; }
    if (document.hidden) return;
    refreshAccountsSilent();
  }, 5000);
}
document.addEventListener('visibilitychange', () => {
  if (document.hidden || !accountsPollable()) return;
  refreshAccountsSilent();
  if (!ACC_POLL) startAccountsPoll();
});

/* ---------- Global refresh / save router ---------- */
/* 用户审计当前子视图：'appeals' | 'penalty' | 'pre_blacklist' */
let AUDIT_ACTIVE_VIEW = 'appeals';
function loadAuditActiveView() {
  if (AUDIT_ACTIVE_VIEW === 'pre_blacklist') return loadPreBlacklist();
  if (AUDIT_ACTIVE_VIEW === 'penalty') return loadPenaltiesList();
  return typeof loadAppealsList === 'function' ? loadAppealsList() : undefined;
}
const ADM_GLOBAL_ACTIONS = {
  accounts: { refresh: () => loadAccountsTab(), save: null },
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
/* 统一归一页签名：映射旧名并校验面板存在，无效时返回空串 */
function admNormalizeTab(raw) {
  const t = ADM_LEGACY_TABS[raw] || raw;
  return ADM_TABS.includes(t) && document.getElementById('tab-' + t) ? t : '';
}
function admRememberTab(name) {
  try { sessionStorage.setItem('zy_admin_last_tab', name); } catch (e) {}
}
function admActivatePanel(name) {
  document.querySelectorAll('.panel').forEach(p => p.classList.toggle('active', p.id === 'tab-' + name));
}
/* 首屏同步选页：不等 initCsrf()，也不发请求、不标记 ADM_TAB_LOADED，首次拉取由启动流程按实时页签执行。
   URL 归一化会清掉查询参数，回调提示须先行暂存 */
const ADM_BOOT_FLAGS = (qs => ({ bound: qs.get('discord_bound') === '1', err: qs.get('error') || '' }))(new URLSearchParams(location.search));
(function admBootInitialTab() {
  const qs = new URLSearchParams(location.search);
  let last = '';
  try { last = sessionStorage.getItem('zy_admin_last_tab') || ''; } catch (e) {}
  const initial = (ADM_BOOT_FLAGS.bound && admNormalizeTab('admin-security'))
    || admNormalizeTab(qs.get('tab'))
    || admNormalizeTab(location.hash.replace(/^#/, ''))
    || admNormalizeTab(last)
    || 'accounts';
  admActivatePanel(initial);
  ADM_ACTIVE_TAB = initial;
  admRememberTab(initial);
  try { history.replaceState({ tab: initial }, '', location.pathname + '#' + initial); } catch (e) {}
})();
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
/* 搜索条件已在离开时清空，切回票务页须从第一页重载明细 */
let ADM_LOT_ITEMS_STALE = false;
/* 切回票务页：刷新实时锅次与放票漏斗。存在未保存的排班草稿时，仅在票务脚本支持 preserveDraft 的前提下整体刷新，
   否则整页回填会覆盖草稿，只重载抽奖明细 */
function admRefreshQuotasOnReturn() {
  const dirty = typeof window.quotasHasUnsavedChanges === 'function' && window.quotasHasUnsavedChanges();
  if (!dirty || /\bpreserveDraft\b/.test(String(loadModelsTab))) loadModelsTab(false, { preserveDraft: true });
  else if (ADM_LOT_ITEMS_STALE) loadLotteryItems(1);
}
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
function showTab(name, opts = { pushHistory: true }) {
  name = admNormalizeTab(name) || 'accounts';
  const isTabSwitch = ADM_ACTIVE_TAB && name !== ADM_ACTIVE_TAB;
  if (isTabSwitch) {
    admClearDrafts(ADM_SENSITIVE_DRAFT_IDS);
    admClearNumericSearchFilters(true, false);
  }
  stopFlPoll();
  stopMonitorPoll();
  stopAccountsPoll();
  admActivatePanel(name);
  admRememberTab(name);
  if (opts.pushHistory !== false && location.hash !== '#' + name) {
    try { history.pushState({ tab: name }, '', location.pathname + '#' + name); } catch (e) {}
  }
  if (typeof window.syncZyPanelDeck === 'function') window.syncZyPanelDeck({ surface: 'admin', closeMenus: true, clearTemp: Boolean(isTabSwitch) });
  pullAdminLayout();
  // 首次进入才回填表单，切回时保留非敏感草稿。手动刷新仍走全局路由。
  if (!ADM_TAB_LOADED.has(name)) {
    ADM_TAB_LOADED.set(name, true);
    if (name === 'quotas') loadModelsTab();
    else ADM_GLOBAL_ACTIONS[name].refresh();
  } else if (name === 'quotas') {
    admRefreshQuotasOnReturn();
  } else if (name === 'accounts') {
    refreshAccountsSilent();
  }
  if (name === 'quotas') ADM_LOT_ITEMS_STALE = false;
  if (name === 'mihomo') startFlPoll();
  if (name === 'monitor') startMonitorPoll();
  if (name === 'accounts') startAccountsPoll();
  admSyncGlobalActions(name);
  // 须在当前页标识更新之后同步，否则菜单仍会高亮上一页
  if (ADM_TREE_CTRL && typeof ADM_TREE_CTRL.syncActive === 'function') ADM_TREE_CTRL.syncActive();
}
/* 后退、前进或手改 #hash 时静默切页，不重复入栈；两个事件接连触发时，后者因页签已一致而直接返回 */
function admSyncTabFromHistory(e) {
  if (ADM_LOCKED) return;
  const rawHash = location.hash.replace(/^#/, '');
  const target = rawHash ? admNormalizeTab(rawHash) : (e && e.type === 'popstate' ? admNormalizeTab(e.state && e.state.tab) : '');
  if (target && target !== ADM_ACTIVE_TAB) showTab(target, { pushHistory: false });
}
window.addEventListener('popstate', admSyncTabFromHistory);
window.addEventListener('hashchange', admSyncTabFromHistory);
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
  accounts: '号池', keys: '密钥', quotas: '票务', settings: '设置', mihomo: '代理',
  monitor: '节点', logs: '日志', audit: '审计', 'admin-security': '安全',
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
/* 可插拔 N 级树：children 继续下钻，tab 为页面叶节点，action 为跨文档动作，enabled: false 的节点不渲染。
   分组与图标须与门户 buildPortalTreeNodes 保持同构；未绑定管理员 Discord 时无法桥接门户，只保留管理终端与『安全』 */
function buildAdminTreeNodes() {
  return [
    {
      id: 'term-user', label: '用户', kind: 'terminal', enabled: ADM_DISCORD_BOUND,
      icon: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
      children: [
        {
          id: 'grp-hall', label: '大厅', icon: '<path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V21h14V9.5"/><path d="M10 21v-6h4v6"/>',
          children: [
            { id: 'leaf-lottery', label: '摇号', action: 'portal-page', targetPage: 'lottery', icon: '<path d="M4 11h16v3a6 6 0 0 1-6 6h-4a6 6 0 0 1-6-6z"/><path d="M2 11h20M9 7c0-1 1-1 1-2M14 7c0-1 1-1 1-2"/>' },
            { id: 'leaf-models', label: '模型', action: 'portal-page', targetPage: 'models', icon: '<path d="m12 3 8 4.5v9L12 21l-8-4.5v-9z"/><path d="m4 7.5 8 4.5 8-4.5M12 12v9"/>' },
            { id: 'leaf-guide', label: '指南', action: 'portal-page', targetPage: 'guide', icon: '<path d="M12 7v14"/><path d="M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z"/>' },
          ],
        },
      ],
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
            { id: 'leaf-keys', label: '密钥', tab: 'keys' },
            { id: 'leaf-quotas', label: '票务', tab: 'quotas' },
          ],
        },
        {
          id: 'grp-net', label: '网络',
          icon: '<circle cx="12" cy="5" r="2.5"/><circle cx="5" cy="19" r="2.5"/><circle cx="19" cy="19" r="2.5"/><path d="M12 7.5V13M12 13l-5.4 3.9M12 13l5.4 3.9"/>',
          children: [
            { id: 'leaf-mihomo', label: '代理', tab: 'mihomo' },
            { id: 'leaf-monitor', label: '节点', tab: 'monitor' },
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
          children: [{ id: 'leaf-settings', label: '设置', tab: 'settings' }],
        },
        {
          id: 'grp-center', label: '中心', icon: '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="11" r="2"/><path d="M6 16a3 3 0 0 1 6 0M15 10h3M15 14h3"/>',
          // 『中心』全局唯一，仅挂载在已解锁的最高权限终端下
          enabled: ADM_DISCORD_BOUND
            ? window.resolveZyCenterOwner(['user', 'admin']) === 'admin'
            : window.resolveZyCenterOwner(['admin']) === 'admin',
          children: [
            { id: 'leaf-ticket', label: '票仓', action: 'portal-page', targetPage: 'ticket', enabled: ADM_DISCORD_BOUND, icon: '<path d="M3 8a2 2 0 0 0 2-2h14a2 2 0 0 0 2 2v2a2 2 0 0 0 0 4v2a2 2 0 0 0-2 2H5a2 2 0 0 0-2-2v-2a2 2 0 0 0 0-4z"/><path d="M13 6v12"/>' },
            { id: 'leaf-profile', label: '我的', action: 'portal-page', targetPage: 'profile', enabled: ADM_DISCORD_BOUND, icon: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="10" r="3"/><path d="M6.5 19a6 6 0 0 1 11 0"/>' },
            { id: 'leaf-admin-security', label: '安全', tab: 'admin-security' },
          ],
        },
      ],
    },
  ];
}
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
  if (typeof window.quotasHasUnsavedChanges === 'function' && window.quotasHasUnsavedChanges()) return true;
  if (typeof window.settingsHasUnsavedChanges === 'function' && window.settingsHasUnsavedChanges()) return true;
  return Boolean((window._FC_STICKY && window._FC_STICKY.autoDirty)
    || (document.getElementById('fcStickyRegion')?.dataset.dirty === '1')
    || (document.getElementById('fcStickyNodeSel')?.dataset.dirty === '1')
    || (document.getElementById('fcStickyNode')?.dataset.dirty === '1'));
}
/* 桥接票据为一次性短时凭证：请求进行中忽略重复触发 */
let ADM_PORTAL_BRIDGING = false;
function setPortalBridging(btn, on) {
  ADM_PORTAL_BRIDGING = on;
  if (!btn) return;
  btn.classList.toggle('is-busy', on);
  if (on) btn.setAttribute('aria-busy', 'true');
  else btn.removeAttribute('aria-busy');
}
async function fetchPortalBridgeUrl(opts) {
  const r = await api('/__zy/admin/portal-bridge', Object.assign({ method: 'POST' }, opts));
  const bridgeUrl = admSafeNavUrl(r && r.bridge_url);
  if (!bridgeUrl) throw new Error('打开门户失败');
  return bridgeUrl;
}
function portalBridgeFailed(e) {
  if (e && (e.status === 400 || /绑定/.test(e.message || ''))) {
    toast(e.message || '请先在「安全」页面绑定管理员 Discord 账号');
    showTab('admin-security');
    checkAdminSession(true);
  } else {
    toast((e && e.message) || '打开门户失败');
  }
}
/* 树菜单中的门户叶节点：本标签页直达目标页 */
async function navigateAdminToPortalPage(targetPage, btn) {
  if (ADM_PORTAL_BRIDGING) return;
  if (admHasUnsavedChanges() && !confirm('当前页面有未保存的配置修改，确认继续前往小锅饭门户吗？')) return;
  /* 主域后台与门户同源，无需桥接票据 */
  if (isAdmPublicSameOrigin()) {
    window.location.assign('/portal#' + encodeURIComponent(targetPage || 'lottery'));
    return;
  }
  setPortalBridging(btn, true);
  try {
    const bridgeUrl = await fetchPortalBridgeUrl({
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ target_page: targetPage })
    });
    window.location.assign(bridgeUrl);
  } catch (e) {
    portalBridgeFailed(e);
  } finally {
    setPortalBridging(btn, false);
  }
}
window.openPortalBridge = async function openPortalBridge(btn) {
  if (ADM_PORTAL_BRIDGING) return;
  if (admHasUnsavedChanges()) {
    if (!confirm('当前页面有未保存的配置修改，确认继续打开小锅饭门户吗？')) return;
  }
  if (isAdmPublicSameOrigin()) {
    let portalWin = null;
    if (window.innerWidth > 820) {
      try {
        portalWin = window.open('/portal', '_blank');
        if (portalWin) portalWin.opener = null;
      } catch {}
    }
    if (!portalWin) window.location.assign('/portal');
    return;
  }
  setPortalBridging(btn, true);
  // 新标签页须在点击的同步调用栈内预开，等票据返回后再开会被浏览器拦截
  let win = null;
  if (window.innerWidth > 820) {
    try {
      win = window.open('about:blank', '_blank');
      if (win) win.opener = null;
    } catch {}
  }
  try {
    const bridgeUrl = await fetchPortalBridgeUrl();
    if (win && !win.closed) win.location.replace(bridgeUrl);
    else window.location.href = bridgeUrl;
  } catch (e) {
    if (win && !win.closed) try { win.close(); } catch {}
    portalBridgeFailed(e);
  } finally {
    setPortalBridging(btn, false);
  }
};
const ADM_TREE_CTRL = window.createZyTreeMenu({
  menu: 'admTreeMenu',
  stack: 'admTreeStack',
  base: 'admTreeBaseBtn',
  nodes: buildAdminTreeNodes,
  surface: 'admin',
  surfaceBreakpoint: 820,
  pinScope: () => 'admin:global',
  getActiveTab: () => ADM_ACTIVE_TAB,
  onSelect: n => admMobGo(n.tab),
  onAction: (n, btn) => n.action === 'portal-page' ? navigateAdminToPortalPage(n.targetPage, btn) : null,
  onRefresh: () => admGlobalRefresh(),
  onSave: () => admGlobalSave(),
  canSave: () => typeof (ADM_GLOBAL_ACTIONS[ADM_ACTIVE_TAB] || {}).save === 'function',
  isBusy: () => ADM_GLOBAL_BUSY,
  opIds: { refresh: 'admTreeRefreshBtn', save: 'admTreeSaveBtn', back: 'admTreeBackBtn' },
  getIcon: n => n.tab ? admNavIcon(n.tab) : '',
  getTitle: n => (n.tab && ADM_TAB_TITLES[n.tab]) || n.label,
});
if (typeof window.initZyPanelDeck === 'function') window.initZyPanelDeck();
admSyncGlobalActions(ADM_ACTIVE_TAB);
ADM_TREE_CTRL.syncActive();
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => admSyncGlobalActions());

/* ---------- 模型配额页事件委托 ---------- */
/* 承接 tab_models.html 与 models_upstreams.js 模板：只认显式白名单动作。
   锅次序号、步长等载荷须转回数字，业务函数内部按严格相等比较 */
document.addEventListener('click', e => {
  const btn = e.target && e.target.closest ? e.target.closest('[data-mod-action]') : null;
  if (!btn || btn.disabled) return;
  const d = btn.dataset;
  switch (d.modAction) {
    case 'bonus-toggle': toggleLotBonusPicker(); break;
    case 'bonus-close': toggleLotBonusPicker(false); break;
    case 'bonus-open': openBonusLotteryWindow(Number(d.modMinutes)); break;
    case 'settle-now': settleLotteryNow(); break;
    case 'grant-direct': openGrantDirectModal(); break;
    case 'lot-daily': applyLotDaily(Number(d.modCount)); break;
    case 'lot-preset': setLotPreset(d.modKey, Number(d.modVal)); break;
    case 'time-add': addLotTime(); break;
    case 'time-preset': applyLotTimePreset(d.modTimes); break;
    case 'time-edit': editLotTime(Number(d.modIdx)); break;
    case 'time-commit': commitLotTime(Number(d.modIdx)); break;
    case 'time-remove': removeLotTime(Number(d.modIdx)); break;
    case 'minutes-step': stepLotMinutes(Number(d.modDelta)); break;
    case 'config-save': saveLotteryConfig(); break;
    case 'window-settle': lotWindowAction(Number(d.modIdx), 'settle_now'); break;
    case 'window-open': lotWindowAction(Number(d.modIdx), 'open_now'); break;
    case 'seed-toggle': toggleLotSeed(Number(d.modIdx)); break;
    case 'seed-copy': lotCopy(d.v, d.modLabel); break;
    case 'items-clear': lotItemsClearSel(); break;
    case 'items-batch': lotItemsBatch(d.modKey); break;
  }
});
document.addEventListener('input', e => {
  const el = e.target && e.target.closest ? e.target.closest('[data-mod-input]') : null;
  if (!el) return;
  switch (el.dataset.modInput) {
    case 'lot-minutes': syncLotUi(); break;
    case 'items-search': onLotItemsSearch(el.value); break;
  }
});
document.addEventListener('change', e => {
  const el = e.target && e.target.closest ? e.target.closest('[data-mod-change]') : null;
  if (!el) return;
  switch (el.dataset.modChange) {
    case 'items-filter': onLotItemsFilter(el.dataset.modKey, el.value); break;
  }
});
document.addEventListener('keydown', e => {
  const el = e.target && e.target.closest ? e.target.closest('[data-mod-keydown]') : null;
  if (!el) return;
  switch (el.dataset.modKeydown) {
    case 'time-edit':
      if (e.key === 'Enter') { e.preventDefault(); commitLotTime(Number(el.dataset.modIdx)); }
      else if (e.key === 'Escape') { e.preventDefault(); cancelLotTimeEdit(); }
      break;
  }
});

/* ---------- 节点状态：单主力机服务链路 ---------- */
const CHAIN_PRIMARY_NODE = 'yunmao-aws-jp';
/* 五单元名称与图标固定，状态只取后端实报值 */
const TOPO_UNITS = [
  { key: 'cloudflared', label: 'Cloudflare Tunnel', icon: '<path d="M7 18a4 4 0 0 1-.6-7.95A6 6 0 0 1 18 9.5a4.25 4.25 0 0 1-.5 8.5z"/>' },
  { key: 'gateway', label: 'Gateway', icon: '<path d="M4 21V9a8 8 0 0 1 16 0v12"/><path d="M9 21V10a3 3 0 0 1 6 0v11M2 21h20"/>' },
  { key: 'aistudio_api', label: 'AIStudio-API', icon: '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M10 2v4M14 2v4M10 18v4M14 18v4M2 10h4M2 14h4M18 10h4M18 14h4"/>' },
  { key: 'waa_signer', label: 'WAA Signer', icon: '<path d="m4 20 1-4L16 5l3 3L8 19z"/><path d="M13 21h7"/>' },
  { key: 'mihomo', label: 'Mihomo', icon: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18 14 14 0 0 1 0-18z"/>' },
];
const CHAIN_PROC_TXT = { ok: '在线', err: '离线', unknown: '未上报' };
const CHAIN_SIGNER_ST = {
  ipc_healthy: ['ok', 'IPC 正常'], daemon_down: ['err', '守护离线'],
  binary_missing: ['err', '二进制缺失'], mock_disabled: ['warn', '模拟禁用'],
};
const CHAIN_GATE_ST = { allow: ['ok', '门禁放行'], grace: ['warn', '防抖宽限'], block: ['err', '熔断阻断'] };
function chainObj(v) { return v && typeof v === 'object' && !Array.isArray(v) ? v : {}; }
/* 归一为 ok / err / unknown；无法识别的取值一律视为未上报，不猜测在线 */
function chainProcState(info) {
  if (info === true || info === 1) return 'ok';
  if (info === false || info === 0) return 'err';
  if (typeof info === 'string') {
    const t = info.trim().toLowerCase();
    if (/^(ok|online|up|running|healthy|active|ready|在线|正常)$/.test(t)) return 'ok';
    return /^(false|offline|down|stopped|dead|inactive|unhealthy|error|failed|离线|异常)$/.test(t) ? 'err' : 'unknown';
  }
  if (!info || typeof info !== 'object') return 'unknown';
  return chainProcState([info.online, info.ok, info.healthy, info.running, info.status, info.state].find(x => x != null && typeof x !== 'object'));
}
/* 名称若是地址、链接或长数字编号则不外显 */
function chainSafeName(name, fallback) {
  const t = String(name ?? '').trim();
  return !t || /\d{1,3}(?:[.-]\d{1,3}){3}|[:/@]|\d{15,}/.test(t) ? fallback : t;
}
function chainLocalNode(overview) {
  const nodes = Array.isArray(overview && overview.nodes) ? overview.nodes.filter(n => n && typeof n === 'object') : [];
  return nodes.find(n => n.is_current) || nodes[0] || {};
}
function chainNodeId(overview) {
  const d = chainObj(overview);
  return String(chainObj(d.service_chain).node_id || chainLocalNode(d).node_id || chainObj(d.peer_sync).node_id || '');
}
/* true 闭站 / false 开站 / null 未上报；只认布尔值 */
function chainMaintClosed(overview) {
  const d = chainObj(overview);
  const chain = chainObj(d.service_chain);
  const v = [chain.maintenance_closed, chainObj(chain.gateway).maintenance_closed, d.maintenance_closed].find(x => typeof x === 'boolean');
  return v === undefined ? null : v;
}
function chainSignerState(raw) {
  const o = chainObj(raw);
  const token = [typeof raw === 'string' ? raw : null, o.status, o.state].find(x => typeof x === 'string' && x) || '';
  const key = token.trim().toLowerCase();
  return Object.hasOwn(CHAIN_SIGNER_ST, key) ? CHAIN_SIGNER_ST[key] : ['unknown', '未上报'];
}
/* 出口门禁：判定口径与代理页共用 fcGateDecision，矛盾信号按阻断处理。
   逐个来源判定后阻断优先：任一来源报阻断，或放行 / 宽限已越过 valid_until（由 fcGateDecision 统一判定），嵌套的放行字样都不得覆盖 */
function chainGate(overview) {
  const d = chainObj(overview);
  const chain = chainObj(d.service_chain);
  const m = chain.mihomo;
  const own = chainObj(m);
  const sources = [own.egress_gate, own.gate, m, chain.egress_gate, d.egress_gate];
  const hits = sources.map((src, i) => {
    /* 前两项是 mihomo 的字符串字段时，期限与阻断标志记在同级对象上 */
    const g = typeof src === 'string' ? { ...(i < 2 ? own : {}), decision: src } : chainObj(src);
    const words = [g.decision, g.gate_state, g.gate, g.state, g.status]
      .map(x => (typeof x === 'string' ? x.trim().toLowerCase() : '')).filter(x => Object.hasOwn(CHAIN_GATE_ST, x));
    const decision = fcGateDecision({ ...g, decision: words.includes('block') ? 'block' : (words[0] || '') });
    return { g, decision };
  }).filter(h => h.decision);
  const hit = hits.find(h => h.decision === 'block') || hits[0];
  if (!hit) return { decision: '', leaf: chainSafeName(own.live_leaf, '') };
  const leaf = [hit.g.live_leaf, own.live_leaf, chainObj(chain.egress_gate).live_leaf, chainObj(d.egress_gate).live_leaf].find(x => typeof x === 'string' && x);
  return { decision: hit.decision, leaf: chainSafeName(leaf, '') };
}
/* 每个单元：proc 为进程存活态，st / txt 为链路展示态，leaf 仅 Mihomo 使用 */
function chainUnits(overview) {
  const d = chainObj(overview);
  const chain = chainObj(d.service_chain);
  const top = chainObj(d.services);
  const svcs = Object.keys(top).length ? top : chainObj(chainLocalNode(d).services);
  const fallback = { ...svcs, aistudio_api: svcs.aistudio_api ?? svcs.aistudio };
  const closed = chainMaintClosed(d);
  const gate = chainGate(d);
  return TOPO_UNITS.map(u => {
    if (u.key === 'waa_signer') {
      const [st, txt] = chainSignerState(chain.waa_signer ?? svcs.waa_signer ?? svcs.signer);
      return { ...u, st, txt, proc: st, procTxt: txt };
    }
    const proc = [chain[u.key], fallback[u.key]].map(chainProcState).find(x => x !== 'unknown') || 'unknown';
    let st = proc, txt = CHAIN_PROC_TXT[proc], leaf = '';
    if (u.key === 'gateway') {
      if (closed === true) [st, txt] = ['warn', '闭站维护'];
      else if (closed === false && proc === 'ok') txt = '开站运行';
    } else if (u.key === 'mihomo') {
      leaf = gate.leaf;
      /* 进程已明确离线时，放行或宽限决策不再可信，如实显示离线 */
      if (gate.decision && (proc !== 'err' || gate.decision === 'block')) [st, txt] = CHAIN_GATE_ST[gate.decision];
    }
    return { ...u, st, txt, leaf, proc, procTxt: CHAIN_PROC_TXT[proc] };
  });
}
const TOPO_ARROW = '<span class="topo-link" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor"><path d="M3 12h17M14 6l6 6-6 6"/></svg></span>';
function chainHtml(units) {
  return `<div class="topo-chain" role="list" aria-label="单主力机服务链路">${units.map(u => `<div class="topo-unit ${u.st}" role="listitem">
      <span class="topo-ico" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor">${u.icon}</svg></span>
      <span class="topo-main"><span class="topo-name">${escHtml(u.label)}</span>${u.leaf ? `<span class="topo-leaf" title="实时活跃叶子">${escHtml(u.leaf)}</span>` : ''}</span>
      <span class="topo-cap ${u.st}">${escHtml(u.txt)}</span>
    </div>`).join(TOPO_ARROW)}</div>`;
}
/* 面板徽标：故障优先，其次闭站、告警、未上报，全部确认正常才亮绿 */
function chainHealth(units, closed) {
  const has = st => units.some(u => u.st === st);
  if (has('err')) return ['b-err', '链路异常'];
  if (closed === true) return ['b-warn', '闭站维护'];
  if (has('warn')) return ['b-warn', '链路告警'];
  if (units.every(u => u.st === 'unknown')) return ['b-dim', '待同步'];
  return has('unknown') ? ['b-dim', '部分未上报'] : ['b-ok', '链路正常'];
}
function renderPeerCluster(overview) {
  const body = document.getElementById('peerClusterBody');
  const badge = document.getElementById('peerHealthBadge');
  const dot = document.getElementById('admMobPeerDot');
  const units = chainUnits(overview);
  const closed = chainMaintClosed(overview);
  const [cls, health] = chainHealth(units, closed);
  if (badge) { badge.className = 'badge ' + cls; badge.textContent = health; }
  if (dot) {
    /* 菜单角标只提示链路故障与告警；闭站维护属于主动状态，不点亮 */
    const faults = units.filter(u => u.st === 'err' || (u.st === 'warn' && u.key !== 'gateway'));
    const level = faults.some(u => u.st === 'err') ? 'err' : (faults.length ? 'warn' : 'hidden');
    dot.className = 'peer-dot adm-peer-dot ' + level;
    dot.title = faults.length ? '服务链路：' + faults.map(u => u.label + ' ' + u.txt).join('、') : health;
  }
  if (!body) return;
  const node = chainSafeName(chainNodeId(overview), CHAIN_PRIMARY_NODE);
  const [siteCls, site] = closed === true ? ['warn', '闭站维护'] : (closed === false ? ['ok', '开站运行'] : ['unknown', '待同步']);
  body.innerHTML = `
    ${chainHtml(units)}
    <div class="peer-grid chain-meta">
      <div class="peer-metric"><span class="k">主力节点</span><span class="v" title="${escAttr(node)}">${escHtml(node)}</span></div>
      <div class="peer-metric"><span class="k">运行模式</span><span class="v">单主力机全栈</span></div>
      <div class="peer-metric"><span class="k">站点状态</span><span class="v ${siteCls}">${site}</span></div>
    </div>
  `;
}
/* 启动预取仅用于点亮菜单角标：监控页已发起过请求则让位，回包期间序号变化也丢弃 */
setTimeout(() => {
  if (typeof getMonitorPollSeq === 'function' && getMonitorPollSeq() > 0) return;
  const seq = typeof getMonitorPollSeq === 'function' ? getMonitorPollSeq() : 0;
  api('/__zy/admin/overview')
    .then(d => {
      if ((typeof getMonitorPollSeq === 'function' ? getMonitorPollSeq() : 0) !== seq) return;
      if (d) renderPeerCluster(d);
    })
    .catch(() => {});
}, 1500);
