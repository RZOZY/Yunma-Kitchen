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
function showTab(name, opts = { pushHistory: true }) {
  name = admNormalizeTab(name) || 'accounts';
  const isTabSwitch = ADM_ACTIVE_TAB && name !== ADM_ACTIVE_TAB;
  if (isTabSwitch) {
    admClearDrafts(ADM_SENSITIVE_DRAFT_IDS);
    admClearNumericSearchFilters(true, false);
  }
  stopFlPoll();
  stopMonitorPoll();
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
            { id: 'leaf-lottery', label: '休栖', action: 'portal-page', targetPage: 'lottery', icon: '<path d="M4 11h16v3a6 6 0 0 1-6 6h-4a6 6 0 0 1-6-6z"/><path d="M2 11h20M9 7c0-1 1-1 1-2M14 7c0-1 1-1 1-2"/>' },
            { id: 'leaf-arena', label: '博弈', action: 'portal-page', targetPage: 'arena', icon: '<path d="M3 12h4l3-7 4 14 3-7h4"/>' },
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
          enabled: ADM_DISCORD_BOUND
            ? window.resolveZyCenterOwner(['user', 'admin']) === 'admin'
            : window.resolveZyCenterOwner(['admin']) === 'admin',
          children: [
            { id: 'leaf-ticket', label: '凭证', action: 'portal-page', targetPage: 'ticket', enabled: ADM_DISCORD_BOUND, icon: '<path d="M3 8a2 2 0 0 0 2-2h14a2 2 0 0 0 2 2v2a2 2 0 0 0 0 4v2a2 2 0 0 0-2 2H5a2 2 0 0 0-2-2v-2a2 2 0 0 0 0-4z"/><path d="M13 6v12"/>' },
            { id: 'leaf-records', label: '调用', action: 'portal-page', targetPage: 'records', enabled: ADM_DISCORD_BOUND, icon: '<path d="M9 6h12M9 12h12M9 18h12M4 6h.01M4 12h.01M4 18h.01"/>' },
            { id: 'leaf-profile', label: '个人', action: 'portal-page', targetPage: 'profile', enabled: ADM_DISCORD_BOUND, icon: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="10" r="3"/><path d="M6.5 19a6 6 0 0 1 11 0"/>' },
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
    case 'safety-step': stepLotSafety(Number(d.modDelta)); break;
    case 'config-save': saveLotteryConfig(); break;
    case 'window-settle': lotWindowAction(Number(d.modIdx), 'settle_now'); break;
    case 'window-open': lotWindowAction(Number(d.modIdx), 'open_now'); break;
    case 'seed-toggle': toggleLotSeed(Number(d.modIdx)); break;
    case 'seed-copy': lotCopy(d.v, d.modLabel); break;
    case 'bucket-edit': editSelectedBucket(); break;
    case 'bucket-add': openModal('modalBucket'); break;
    case 'items-clear': lotItemsClearSel(); break;
    case 'items-batch': lotItemsBatch(d.modKey); break;
  }
});
document.addEventListener('input', e => {
  const el = e.target && e.target.closest ? e.target.closest('[data-mod-input]') : null;
  if (!el) return;
  switch (el.dataset.modInput) {
    case 'lot-minutes': syncLotUi(); break;
    case 'lot-safety-pct': onLotSafetyPctInput(el.value); break;
    case 'items-search': onLotItemsSearch(el.value); break;
  }
});
document.addEventListener('change', e => {
  const el = e.target && e.target.closest ? e.target.closest('[data-mod-change]') : null;
  if (!el) return;
  switch (el.dataset.modChange) {
    case 'lot-safety-pct': syncLotSafetyPctDisplay(); break;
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

