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
/* 头像加载失败即移除；error 事件不冒泡，须在捕获阶段监听 */
document.addEventListener('error', e => { const t = e.target; if (t && t.matches && t.matches('img[data-zy-avatar-img]')) t.remove(); }, true);
/* ---------- 后台中央事件委托：只认显式白名单动作，未知值一律忽略 ---------- */
function runAdmAction(btn) {
  switch (btn.dataset.admAction) {
    /* 当前会话；portal-bridge 须留在点击的同步调用栈内，前面不得有 await，否则新标签页会被浏览器拦截 */
    case 'portal-bridge': openPortalBridge(btn); break;
    case 'lock': lockAdminSession(btn); break;
    case 'logout': logoutAdmin(); break;
    /* 管理员 Discord、密码、TOTP 与信任设备 */
    case 'discord-bind': startAdminDiscordBind(); break;
    case 'discord-save': saveAdminDiscord(); break;
    case 'discord-unbind': unbindAdminDiscord(); break;
    case 'password-change': changeAdminPassword(); break;
    case 'totp-setup': setupAdminTotp(); break;
    case 'totp-disable': disableAdminTotp(); break;
    case 'totp-copy': copyAdminTotpSecret(); break;
    case 'totp-enable': enableAdminTotp(); break;
    case 'sessions-revoke': revokeAdminSessions(); break;
    case 'devices-revoke-others': revokeAdminDevicesMode('others', btn); break;
    case 'devices-revoke-all': revokeAdminDevicesMode('all', btn); break;
    /* 站点设置 */
    case 'maint-toggle': toggleMaintClosedSwitch(); break;
    case 'ann-add': addAnnouncementItem(); break;
    /* 弹窗 */
    case 'modal-close': closeModal(btn.dataset.admModal); break;
    case 'ban-pick': banPickReason(btn); break;
    case 'ban-confirm': confirmBan(); break;
    case 'stepup-cancel': cancelStepUp(); break;
    case 'stepup-totp': submitStepUpTotp(); break;
    case 'local-bat-download': closeModal('modalLocalGuide'); toast('已下载，双击运行即可'); break;
    case 'import-paste': pasteImpCookies(); break;
    case 'import-run': doImportAccounts(); break;
    case 'pr-add': addPrimaryRoleRow(); break;
    case 'pr-preview': previewPrimaryRoles(); break;
    case 'pr-save': savePrimaryRoles(false); break;
    case 'pr-save-evict': savePrimaryRoles(true); break;
    case 'bucket-save': saveBucket(); break;
    case 'grant-submit': submitGrantDirect(); break;
    case 'reason-cancel': admReasonDone(false); break;
    case 'reason-confirm': admReasonDone(true); break;
    case 'fc-url-save': saveFcUrlProfile(); break;
    case 'fc-yaml-save': saveFcYamlProfile(); break;
    case 'fc-meta-save': saveFcProfileMeta(); break;
    case 'fc-rules-insert': insertAnthropicOverrideRule(); break;
    case 'fc-rules-save': saveFcOverrideRules(); break;
  }
}
/* 在弹窗内按下、拖到遮罩才松开时，浏览器会把 click 派发给遮罩，须按落点排除以免误关 */
let _admPointerDownEl = null;
document.addEventListener('pointerdown', e => { _admPointerDownEl = e.target; }, { capture: true, passive: true });
document.addEventListener('click', e => {
  const downEl = _admPointerDownEl;
  _admPointerDownEl = null;
  const btn = e.target && e.target.closest
    ? e.target.closest('[data-pk-register], [data-stepup-pk-scope], [data-adm-action], [data-pk-delete], [data-device-revoke], [data-adm-backdrop]')
    : null;
  if (!btn || btn.disabled) return;
  if (btn.dataset.admBackdrop) {
    if (e.target === btn && (!downEl || downEl === btn)) dismissAdmModal(btn.dataset.admBackdrop);
  } else if (btn.dataset.pkRegister) registerAdminPasskey(btn.dataset.pkRegister, btn);
  else if (btn.dataset.stepupPkScope) stepUpPasskey(btn.dataset.stepupPkScope, btn);
  else if (btn.dataset.admAction) runAdmAction(btn);
  else if (btn.dataset.pkDelete) deleteAdminPasskey(btn.dataset.pkDelete);
  else if (btn.dataset.deviceRevoke) revokeAdminDevice(btn.dataset.deviceRevoke, btn.dataset.deviceCurrent === '1', btn);
});
document.addEventListener('input', e => {
  const el = e.target && e.target.closest ? e.target.closest('[data-adm-input]') : null;
  if (!el) return;
  switch (el.dataset.admInput) {
    case 'ban-reason': banSyncPills(); break;
  }
});
document.addEventListener('change', e => {
  const el = e.target && e.target.closest ? e.target.closest('[data-adm-change]') : null;
  if (!el) return;
  switch (el.dataset.admChange) {
    case 'pr-ranked': onPrRankedToggle(el.checked); break;
    case 'pr-min-ranked': onPrMinRankedChange(el.value); break;
  }
});
document.addEventListener('keydown', e => {
  const el = e.target && e.target.closest ? e.target.closest('[data-adm-keydown]') : null;
  if (!el) return;
  switch (el.dataset.admKeydown) {
    case 'reason-enter': if (e.key === 'Enter') admReasonDone(true); break;
  }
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
/* 点遮罩与按 Escape 的统一关闭入口：二次验证与填写原因弹窗须走各自的取消流程，以便结束等待中的操作 */
function dismissAdmModal(id) {
  if (id === 'modalStepUp') cancelStepUp();
  else if (id === 'modalAdmReason' && typeof admReasonDone === 'function') admReasonDone(false);
  else closeModal(id);
}
/* 只关闭最上层弹窗；无弹窗时的菜单收起由 createZyTreeMenu 自行处理 */
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    const open = Array.from(document.querySelectorAll('.modal-bg.open'));
    const top = open[open.length - 1];
    if (!top) return;
    dismissAdmModal(top.id);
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
