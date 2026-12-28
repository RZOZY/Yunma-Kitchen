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
/* 闲置锁屏与高危二次验证是两回事：各传输层须先判定锁屏，再判定 step-up */
function isAdminLockedResponse(status, data) {
  if (status !== 401 || !data || typeof data !== 'object') return false;
  return data.code === 'admin_locked' || data.error === 'admin_locked' || data.detail === 'admin_locked';
}
/* 附带 HTTP 状态与后端错误码，供调用方区分 409 last_2fa_protected 等业务拒绝 */
function admHttpError(message, status, data) {
  const err = new Error(message || `HTTP ${status}`);
  const d = data && typeof data === 'object' ? data : {};
  err.status = status;
  err.code = [d.code, d.error, d.error && d.error.code, d.detail].find(v => typeof v === 'string' && /^\w+$/.test(v)) || '';
  return err;
}
function admLockedError(data) {
  return admHttpError((data && data.message) || '管理会话已闲置超时锁定，请重新验证', 401, { code: 'admin_locked' });
}
function isStepUpRequired(status, data) {
  if (status === 428) return true;
  if (status !== 403 || !data || typeof data !== 'object') return false;
  return data.error === 'stepup_required' || data.detail === 'stepup_required' || data.code === 'stepup_required';
}
/* 主域同源后台失权后，受保护路径一律以 404 隐身。会话与令牌等基础接口的 404 即代表失权；
   业务接口的 404 可能只是目标不存在，须经只读会话探针确认后才锁屏，否则放行给调用方按原错误处理 */
const ADM_STEALTH_DIRECT_RE = /^\/__zy\/admin\/(?:auth\/(?:session|touch)|csrf)(?:[?#]|$)/;
async function guardPublicStealth404(url, status) {
  if (status !== 404 || !isAdmPublicSameOrigin()) return;
  if (ADM_STEALTH_DIRECT_RE.test(url)) handleAdminLocked({ manual: false });
  else if (!(await verifyPublicSessionOn404())) return;
  throw admLockedError();
}
/* 单飞只读探针，不续期；返回 true 表示已确认失权并锁屏，网络异常按会话仍有效处理 */
let _adm404Flight = null;
function verifyPublicSessionOn404() {
  if (ADM_LOCKED) return Promise.resolve(true);
  if (_adm404Flight) return _adm404Flight;
  _adm404Flight = (async () => {
    const r = await fetch('/__zy/admin/auth/session', { cache: 'no-store', credentials: 'same-origin' });
    const locked = r.status === 404
      || (r.status === 401 && isAdminLockedResponse(r.status, await r.json().catch(() => null)));
    if (locked) handleAdminLocked({ manual: false });
    return locked;
  })().catch(() => false).finally(() => { _adm404Flight = null; });
  return _adm404Flight;
}
/* 操作本身成功但导致当前身份失权（如解绑或换绑管理员 Discord）：立即退出后台 */
function settleAdminLockedOk(data) {
  handleAdminLocked({
    manual: true,
    redirectUrl: (typeof data.redirect_url === 'string' && data.redirect_url) || (isAdmPublicSameOrigin() ? '/portal' : '/login?locked=1'),
  });
}
async function api(url, opts = {}, _stepUpRetried = false, _csrfRetried = false) {
  opts.headers = Object.assign({}, opts.headers || {});
  const tok = readCsrfCookie() || CSRF;
  if (tok) opts.headers['X-CSRF-Token'] = tok;
  const r = await fetch(url, opts);
  await guardPublicStealth404(url, r.status);
  const ct = r.headers.get('content-type') || '';
  const data = ct.includes('application/json') ? await r.json() : await r.text();
  if (isAdminLockedResponse(r.status, data)) {
    handleAdminLocked({ manual: false });
    throw admLockedError(data);
  }
  if (!_csrfRetried && isCsrfFailure(r.status, data)) {
    await initCsrf();
    if (ADM_LOCKED) throw admLockedError();
    return api(url, opts, _stepUpRetried, true);
  }
  if (!_stepUpRetried && isStepUpRequired(r.status, data)) {
    const ok = await ensureStepUp(data && data.methods, true);
    if (ok) return api(url, opts, true, _csrfRetried);
    throw new Error('已取消高危操作二次验证');
  }
  if (!r.ok) {
    throw admHttpError(data && (data.detail || data.message || (data.error && data.error.message) || data.error), r.status, data);
  }
  if (data && data.admin_locked === true) settleAdminLockedOk(data);
  return data;
}
/* 面板布局同步专用传输：只附带并按需刷新 CSRF，原样返回 Response；后台静默请求绝不唤起二次验证弹窗 */
async function admLayoutTransport(url, init, _csrfRetried = false) {
  const headers = Object.assign({}, init && init.headers);
  const tok = readCsrfCookie() || CSRF;
  if (tok) headers['X-CSRF-Token'] = tok;
  const r = await fetch(url, Object.assign({}, init, { headers }));
  if (r.status === 404 && isAdmPublicSameOrigin()) {
    handleAdminLocked({ manual: false });
    return r;
  }
  /* 读取副本判断失败原因，保证返回的响应体仍可由调用方解析 */
  if (r.status === 401 && isAdminLockedResponse(r.status, await r.clone().json().catch(() => null))) {
    handleAdminLocked({ manual: false });
    return r;
  }
  if (!_csrfRetried && r.status === 403 && isCsrfFailure(r.status, await r.clone().text())) {
    await initCsrf();
    if (ADM_LOCKED) return r;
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

/* ---------- 管理会话：绑定态同步、闲置锁屏与真实交互续期 ---------- */
/* 是否已绑定管理员 Discord，决定树菜单拓扑；读取到会话状态前按未绑定的应急形态展示 */
let ADM_DISCORD_BOUND = false;
let ADM_PORTAL_URL = '';
/* 后端下发的『当前主机与门户同源』裁决；未下发前为 null，按主机名推断 */
let ADM_SAME_ORIGIN_PORTAL = null;
/* 绑定态每次采纳后递增，用于丢弃更早发出、迟到返回的会话查询结果 */
let _admBoundSeq = 0;
let ADM_LOCKED = false;
let _admLockBusy = false;
let _admLockDeferred = false;
const ADM_LOOPBACK_RE = /^(?:localhost|127(?:\.\d+){3}|\[?::1\]?)$/i;
function isAdmLoopback(host) {
  return ADM_LOOPBACK_RE.test(String(host || '').replace(/\.+$/, ''));
}
function admBaseHost(host) {
  return host.replace(/\.+$/, '').replace(/^(?:admin|www)\./, '');
}
/* 当前是否为主域同源后台（与门户同一主机）；管理子域、www 与本地回环均不属于 */
function isAdmPublicSameOrigin() {
  const host = String(window.location.hostname || '').replace(/\.+$/, '').toLowerCase();
  if (!host || isAdmLoopback(host)) return false;
  if (typeof ADM_SAME_ORIGIN_PORTAL === 'boolean') return ADM_SAME_ORIGIN_PORTAL;
  if (/^\d+(?:\.\d+){3}$/.test(host) || host.includes(':') || !host.includes('.')) return false;
  return host === admBaseHost(host);
}
function syncAdmSameOriginPortal(data) {
  if (typeof data.same_origin_portal === 'boolean') ADM_SAME_ORIGIN_PORTAL = data.same_origin_portal;
}
/* 仅允许站内绝对路径，或同源、已配置门户域、同一父域主机的 http(s) 地址；回环地址仅限同源；
   反斜杠与控制字符会被浏览器规范化为其他地址，一并拒绝 */
function admSafeNavUrl(raw) {
  if (typeof raw !== 'string' || /[\\\u0000-\u001f\u007f]/.test(raw)) return '';
  if (/^\/(?!\/)/.test(raw)) return raw;
  if (!/^https?:\/\/[^/]/i.test(raw)) return '';
  try {
    const here = window.location;
    const url = new URL(raw);
    if (url.username || url.password) return '';
    if (url.origin === here.origin) return raw;
    if (isAdmLoopback(here.hostname) || isAdmLoopback(url.hostname)) return '';
    const secure = url.protocol === 'https:';
    if (!secure && url.protocol !== here.protocol) return '';
    if (ADM_PORTAL_URL && new URL(ADM_PORTAL_URL, here.origin).origin === url.origin) return raw;
    /* 管理域可使用 admin 以外的前缀，故直接上级主机同样视为门户父域 */
    const parent = here.hostname.replace(/^[^.]+\./, '');
    const related = admBaseHost(url.hostname) === admBaseHost(here.hostname)
      || (parent.includes('.') && !/^[\d.]+$/.test(parent) && url.hostname === parent);
    return secure && (!url.port || url.port === here.port) && related ? raw : '';
  } catch {
    return '';
  }
}
function syncAdmDiscordBound(bound) {
  _admBoundSeq++;
  if (bound === ADM_DISCORD_BOUND) return;
  ADM_DISCORD_BOUND = bound;
  ADM_TREE_CTRL.render();
}
/* 锁屏后的去向：主域的 /login 恒为 404，锁屏或身份清退一律退回 /portal；管理子域与本地回环回到登录页 */
function admLockTarget(manual, redirectUrl) {
  if (isAdmPublicSameOrigin()) return '/portal';
  return (manual && ADM_DISCORD_BOUND === true ? admSafeNavUrl(redirectUrl) : '') || '/login?locked=1';
}
const ADM_LOCK_CLEAR_INPUTS = 'input[type="password"], #aasTotpCode, #stepUpCode, .modal-bg textarea, .modal-bg input:not([type="checkbox"]):not([type="radio"])';
/* 锁屏收敛只执行一次；清场任一步出错都不得阻断跳转 */
function handleAdminLocked({ manual = false, redirectUrl = '' } = {}) {
  if (ADM_LOCKED) return;
  /* 管理子域主动锁定在途时，其他接口先收到 401 须让位于主动锁定以保留 portal_url；
     主域同源锁屏统一退回 /portal，已确认失权时立即收敛，不等待可能卡住的锁屏请求 */
  if (_admLockBusy && !manual && !isAdmPublicSameOrigin()) { _admLockDeferred = true; return; }
  ADM_LOCKED = true;
  [
    stopFlPoll,
    stopMonitorPoll,
    () => { if (window.ZyLayoutPrefs) window.ZyLayoutPrefs.abortPending('admin'); },
    () => {
      admClearDrafts(ADM_SENSITIVE_DRAFT_IDS);
      document.querySelectorAll(ADM_LOCK_CLEAR_INPUTS).forEach(el => { el.value = ''; });
      ADMIN_TOTP_SECRET = '';
      ['aasTotpSecret', 'aasTotpQr'].forEach(id => { const el = document.getElementById(id); if (el) el.textContent = ''; });
      const uri = document.getElementById('aasTotpUri');
      if (uri) uri.href = '#';
    },
    cancelStepUp,
    () => { if (typeof admReasonDone === 'function') admReasonDone(false); },
    () => document.querySelectorAll('.modal-bg.open').forEach(bg => closeModal(bg.id)),
  ].forEach(step => { try { step(); } catch (e) { console.error(e); } });
  STEPUP_UNTIL = 0;
  window.location.replace(admLockTarget(manual, redirectUrl));
}
async function lockAdminSession(btn) {
  if (ADM_LOCKED || _admLockBusy) return;
  _admLockBusy = true;
  if (btn) btn.disabled = true;
  try {
    const j = await zyRawPost('/__zy/admin/auth/lock', {});
    const publicRedirect = isAdmPublicSameOrigin() ? admSafeNavUrl(j.redirect_url) : '';
    handleAdminLocked({ manual: true, redirectUrl: publicRedirect || admSafeNavUrl(j.portal_url) || ADM_PORTAL_URL });
  } catch (e) {
    /* 会话已先行超时或隐身 404 锁定：错误提示让位于锁屏跳转 */
    if (!ADM_LOCKED && !_admLockDeferred) toast((e && e.message) || '锁定失败，请重试');
  } finally {
    _admLockBusy = false;
    if (btn) btn.disabled = false;
    if (_admLockDeferred) handleAdminLocked({ manual: false });
  }
}
/* 仅真实用户交互可续期 30 分钟闲置锁屏；轮询与窗口焦点事件绝不能走到这里 */
const ADM_TOUCH_GAP_MS = 60000;
let _admTouchAt = 0;
function touchAdminSession(e) {
  if (!e.isTrusted || ADM_LOCKED || _admLockBusy) return;
  const now = Date.now();
  if (Math.abs(now - _admTouchAt) < ADM_TOUCH_GAP_MS) return;
  _admTouchAt = now;
  /* 锁屏由 zyRawPost 统一收敛，其余失败静默，等待下一次交互 */
  zyRawPost('/__zy/admin/auth/touch', {}).catch(() => {});
}
['pointerdown', 'keydown', 'submit'].forEach(type => document.addEventListener(type, touchAdminSession, { capture: true, passive: true }));
/* 只读核验会话，不续期；切回窗口时多个事件接连触发，由单飞与短节流合并，force 跳过节流 */
const ADM_SESSION_GAP_MS = 1000;
let _admSessionAt = 0;
let _admSessionFlight = null;
function checkAdminSession(force) {
  if (_admSessionFlight) return _admSessionFlight;
  if (ADM_LOCKED) return Promise.resolve();
  const now = Date.now();
  if (!force && Math.abs(now - _admSessionAt) < ADM_SESSION_GAP_MS) return Promise.resolve();
  _admSessionAt = now;
  _admSessionFlight = readAdminSession().catch(() => {}).finally(() => { _admSessionFlight = null; });
  return _admSessionFlight;
}
async function readAdminSession() {
  const seq = _admBoundSeq;
  const r = await fetch('/__zy/admin/auth/session', { credentials: 'same-origin', cache: 'no-store' });
  /* 隐身 404 的响应体不保证为 JSON，须先于解析判定 */
  if (r.status === 404 && isAdmPublicSameOrigin()) { handleAdminLocked({ manual: false }); return; }
  const data = await r.json();
  if (isAdminLockedResponse(r.status, data)) { handleAdminLocked({ manual: false }); return; }
  if (!r.ok || !data || typeof data !== 'object') return;
  syncAdmSameOriginPortal(data);
  if (typeof data.portal_url === 'string') ADM_PORTAL_URL = admSafeNavUrl(data.portal_url);
  if (typeof data.discord_bound === 'boolean' && seq === _admBoundSeq) syncAdmDiscordBound(data.discord_bound);
}
function checkAdminSessionIfVisible() {
  if (!document.hidden) checkAdminSession(false);
}
window.addEventListener('focus', checkAdminSessionIfVisible);
document.addEventListener('visibilitychange', checkAdminSessionIfVisible);
/* 从往返缓存恢复的页面可能早已锁定，须立即核验 */
window.addEventListener('pageshow', e => checkAdminSession(e.persisted));
/* 安全页与二次验证弹窗的按钮统一走事件委托 */
document.addEventListener('click', e => {
  const btn = e.target && e.target.closest
    ? e.target.closest('[data-pk-register], [data-stepup-pk-scope], [data-adm-action="lock"], [data-pk-delete]')
    : null;
  if (!btn) return;
  if (btn.dataset.pkRegister) registerAdminPasskey(btn.dataset.pkRegister, btn);
  else if (btn.dataset.stepupPkScope) stepUpPasskey(btn.dataset.stepupPkScope, btn);
  else if (btn.dataset.admAction === 'lock') lockAdminSession(btn);
  else if (btn.dataset.pkDelete) deleteAdminPasskey(btn.dataset.pkDelete);
});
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
  await guardPublicStealth404(url, r.status);
  const j = await r.json().catch(() => ({}));
  if (isAdminLockedResponse(r.status, j)) {
    handleAdminLocked({ manual: false });
    throw admLockedError(j);
  }
  if (!_csrfRetried && isCsrfFailure(r.status, j)) {
    await initCsrf();
    if (ADM_LOCKED) throw admLockedError();
    return zyRawPost(url, body, true);
  }
  /* 主动锁定的回包由 lockAdminSession 自行收敛，以保留其门户回跳地址 */
  if (r.ok && j && j.admin_locked === true && url !== '/__zy/admin/auth/lock') {
    settleAdminLockedOk(j);
    return j;
  }
  if (!r.ok || j.success === false) throw admHttpError(j.message || j.detail || (j.error && (j.error.message || j.error)), r.status, j);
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
  if (ADM_LOCKED) return Promise.resolve(false);
  if (!force && stepUpActive()) return Promise.resolve(true);
  if (_stepUpPending) return _stepUpPending.promise;
  const list = (Array.isArray(methods) && methods.length) ? methods : ['totp', 'passkey'];
  const hasTotp = list.includes('totp');
  const hasPk = list.includes('passkey') && Boolean(window.PublicKeyCredential);
  document.getElementById('stepUpTotpBox').classList.toggle('hidden', !hasTotp);
  document.getElementById('stepUpPkBtn').classList.toggle('hidden', !hasPk);
  /* 仅当同时存在父域与旧管理域密钥时展示旧管理域回退入口；主域无法使用旧管理域密钥，始终隐藏 */
  const showLegacy = !isAdmPublicSameOrigin() && Boolean(hasPk && ADMIN_AUTH && ADMIN_AUTH.has_parent_passkey && ADMIN_AUTH.has_legacy_passkey);
  document.getElementById('stepUpLegacyPkBtn').classList.toggle('hidden', !showLegacy);
  document.getElementById('stepUpOr').classList.toggle('hidden', !(hasTotp && hasPk));
  document.getElementById('stepUpCode').value = '';
  document.getElementById('stepUpTotpBtn').disabled = false;
  setStepUpPkDisabled(false);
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
/* 两个 Passkey 入口共用同一次验证流程，须同时禁用与恢复 */
function setStepUpPkDisabled(off) {
  ['stepUpPkBtn', 'stepUpLegacyPkBtn'].forEach(id => { const b = document.getElementById(id); if (b) b.disabled = off; });
}
async function stepUpPasskey(rpScope, btnEl) {
  const pending = _stepUpPending;
  if (!pending) return;
  if (!window.PublicKeyCredential || !navigator.credentials) { setStepUpMsg('当前浏览器不支持 Passkey', 'err'); return; }
  if (_stepUpPkOwner === pending) return;
  _stepUpPkOwner = pending;
  setStepUpPkDisabled(true);
  if (btnEl) btnEl.setAttribute('aria-busy', 'true');
  setStepUpMsg('请在设备上完成指纹或硬件密钥验证...');
  try {
    const optBody = rpScope === 'admin_host' && !isAdmPublicSameOrigin() ? { rp_scope: 'admin_host' } : {};
    const res = await zyRawPost('/__zy/admin/auth/stepup/passkey/options', optBody);
    if (_stepUpPending !== pending) return;
    if (res.has_legacy_fallback === true && !isAdmPublicSameOrigin()) document.getElementById('stepUpLegacyPkBtn').classList.remove('hidden');
    const o = zyPkOptions(res);
    const publicKey = Object.assign({}, o, { challenge: zyB64uToBuf(o.challenge) });
    if (Array.isArray(o.allowCredentials)) publicKey.allowCredentials = o.allowCredentials.map(c => Object.assign({}, c, { id: zyB64uToBuf(c.id) }));
    const cred = await navigator.credentials.get({ publicKey });
    if (_stepUpPending !== pending) return;
    if (!cred) throw new Error('未获取到 Passkey 凭据');
    const payload = { credential: zyAssertionJson(cred) };
    if (res.challenge_ticket) payload.challenge_ticket = res.challenge_ticket;
    const j = await zyRawPost('/__zy/admin/auth/stepup/passkey/verify', payload);
    if (_stepUpPending !== pending) return;
    setStepUpMsg('验证通过', 'ok');
    finishStepUp(true, j.stepup_valid_until || j.valid_until, pending);
  } catch (e) {
    if (_stepUpPending !== pending) return;
    setStepUpMsg(e && e.name === 'NotAllowedError' ? '已取消 Passkey 验证或操作超时' : (e.message || 'Passkey 验证失败'), 'err');
  } finally {
    if (_stepUpPkOwner === pending) {
      _stepUpPkOwner = null;
      if (btnEl) btnEl.removeAttribute('aria-busy');
    }
    if (_stepUpPending === pending) setStepUpPkDisabled(false);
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
  if (ADM_LOCKED) return;
  const note = document.getElementById('aasFallbackNote');
  try {
    const cfg = await api('/__zy/admin/auth/config');
    if (ADM_LOCKED) return;
    ADMIN_AUTH = (cfg && typeof cfg === 'object') ? cfg : {};
    if (note) note.classList.add('hidden');
  } catch (e) {
    if (ADM_LOCKED) return;
    ADMIN_AUTH = ADMIN_AUTH || {};
    if (note) note.classList.remove('hidden');
  }
  renderAdminAuth(ADMIN_AUTH);
}
/* 共享父域密钥可通用于门户提权与后台登录；归属为空或仅限管理域的旧密钥只能在后台使用 */
function isParentScopePasskey(pk, cfg) {
  const norm = v => String(v || '').trim().toLowerCase().replace(/:\d+$/, '');
  const rp = norm(pk.rp_id);
  if (!rp) return false;
  const parent = norm(cfg.parent_rp_id);
  if (parent) return rp === parent;
  /* 未下发父域时按管理域推断；本地回环只有单一主机，视为通用 */
  const host = norm(cfg.admin_host);
  return host.endsWith('.' + rp) || (rp === host && /^(localhost|127\.0\.0\.1)$/.test(rp));
}
const PK_ATTACHMENT_LABELS = { platform: '本机指纹', 'cross-platform': '硬件密钥' };
function pkBadgesHtml(pk, cfg) {
  const kind = PK_ATTACHMENT_LABELS[pk.attachment];
  const legacy = '旧管理域专属' + (pk.rp_id ? ` · ${pk.rp_id}` : '');
  return (kind ? `<span class="badge b-dim">${kind}</span>` : '')
    + (isParentScopePasskey(pk, cfg)
      ? `<span class="badge b-ok" title="${escAttr(pk.rp_id)}">父域通用</span>`
      : `<span class="badge b-warn" title="${escAttr(legacy)}">${escAttr(legacy)}</span>`);
}
let _admBoundCfg = null;
function renderAdminAuth(cfg) {
  cfg = cfg || {};
  syncAdmSameOriginPortal(cfg);
  /* 二次验证后会用旧配置就地重绘，同一份配置只采纳一次绑定态；读取失败的空配置不含该字段，保持现状 */
  if (cfg !== _admBoundCfg && 'admin_discord_id' in cfg) {
    _admBoundCfg = cfg;
    syncAdmDiscordBound(Boolean(cfg.admin_discord_id));
  }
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
          <div class="aas-pk-title-row">
            <span class="aas-pk-name" title="${escAttr(pk.name || pk.id)}">${escAttr(pk.name || '未命名 Passkey')}</span>
            <span class="aas-pk-badges">${pkBadgesHtml(pk, cfg)}</span>
          </div>
          <span class="aas-pk-meta">添加于 ${zyTs(pk.created_at)} · 最近使用 ${zyTs(pk.last_used_at)}</span>
        </div>
        <button class="btn btn-red btn-sm" type="button" data-pk-delete="${escAttr(pk.id)}">删除</button>
      </div>`).join('') : '<div class="aas-note">暂无已注册的 Passkey，添加后可在登录页使用指纹或硬件密钥一键进入。</div>';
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
    if (ADM_LOCKED) return;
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
    if (ADM_LOCKED) return;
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
/* 移除验证方式失败的统一提示：后端拒绝移除最后一种二步验证时给出可读原因 */
function toastRemove2faError(e) {
  if (e.status !== 409 && e.code !== 'last_2fa_protected') { toast(e.message); return; }
  if (/^(HTTP 409|last_2fa_protected)$/.test(e.message)) e.message = '';
  toast(e.message || '不可移除最后一种二步验证方式，请先添加备用验证方式后再移除。');
}
async function disableAdminTotp() {
  if (!confirm('确认停用 TOTP 动态验证码？')) return;
  try {
    await api('/__zy/admin/auth/totp/disable', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
    });
    toast('TOTP 已停用');
    loadAdminAuthConfig();
  } catch (e) { toastRemove2faError(e); }
}

function zyPkCreate(o) {
  // authenticatorSelection / residentKey / userVerification are passed through untouched from the server
  const publicKey = Object.assign({}, o, { challenge: zyB64uToBuf(o.challenge) });
  if (o.user) publicKey.user = Object.assign({}, o.user, { id: zyB64uToBuf(o.user.id) });
  if (Array.isArray(o.excludeCredentials)) publicKey.excludeCredentials = o.excludeCredentials.map(c => Object.assign({}, c, { id: zyB64uToBuf(c.id) }));
  return navigator.credentials.create({ publicKey });
}
function zyPkErrZh(e) {
  const name = (e && e.name) || '';
  const msg = String((e && e.message) || '');
  if (name === 'NotAllowedError') return '已取消 Passkey 操作或等待超时，请重试';
  if (name === 'InvalidStateError') return '本设备已注册过 Passkey，无需重复添加';
  if (name === 'NotSupportedError' || name === 'UnknownError' || /credential manager/i.test(msg)) {
    return '当前设备系统凭据管理器不支持本机指纹，可尝试点击「硬件密钥」、更换浏览器，或使用动态验证码';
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
  try {
    const rawOpt = await api('/__zy/admin/auth/passkey/register/options', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name, attachment })
    });
    const cred = await zyPkCreate(zyPkOptions(rawOpt));
    if (!cred) throw new Error('未创建 Passkey 凭据');
    const transports = (cred.response && typeof cred.response.getTransports === 'function') ? cred.response.getTransports() : [];
    const payload = {
      name,
      credential: {
        id: cred.id, rawId: zyBufToB64u(cred.rawId), type: cred.type,
        response: {
          attestationObject: zyBufToB64u(cred.response.attestationObject),
          clientDataJSON: zyBufToB64u(cred.response.clientDataJSON),
          transports,
        },
      },
    };
    if (rawOpt && rawOpt.challenge_ticket) payload.challenge_ticket = rawOpt.challenge_ticket;
    await api('/__zy/admin/auth/passkey/register/verify', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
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
  } catch (e) { toastRemove2faError(e); }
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
    const r = await fetch('/__zy/admin/csrf', { credentials: 'same-origin', cache: 'no-store' });
    if (r.status === 404 && isAdmPublicSameOrigin()) { handleAdminLocked({ manual: false }); return; }
    const z = await r.json();
    if (isAdminLockedResponse(r.status, z)) { handleAdminLocked({ manual: false }); return; }
    if (z && z.csrf) CSRF = z.csrf;
  } catch {}
  readCsrfCookie();
}
async function logoutAdmin() {
  if (ADM_LOCKED) return;
  if (window.ZyLayoutPrefs) window.ZyLayoutPrefs.abortPending('admin');
  stopFlPoll();
  stopMonitorPoll();
  try {
    await api('/__gateway/logout', { method: 'POST' });
  } catch (e) {
    /* 会话已先行失权：跳转由锁屏流程负责；其余失败留在原页，不伪造已退出 */
    if (ADM_LOCKED) return;
    if (ADM_ACTIVE_TAB === 'mihomo') startFlPoll();
    if (ADM_ACTIVE_TAB === 'monitor') startMonitorPoll();
    toast(e.message);
    return;
  }
  if (ADM_LOCKED) return;
  window.location.href = isAdmPublicSameOrigin() ? '/portal' : '/login';
}
