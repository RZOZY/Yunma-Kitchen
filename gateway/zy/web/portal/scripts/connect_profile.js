const VALID_PORTAL_PAGES = ['lottery', 'arena', 'ticket', 'models', 'records', 'profile', 'guide'];
/* 旧版深链别名，统一归一到现行页面 */
const PORTAL_PAGE_ALIASES = { connect: 'ticket', lotlog: 'ticket', credentials: 'ticket', calls: 'records', reputation: 'profile', help: 'guide', docs: 'guide' };
/* 接受页面名、旧别名或带 # 的 hash；无法识别时返回空串 */
function resolvePortalPage(raw) {
  const key = String(raw || '').replace(/^#/, '');
  if (VALID_PORTAL_PAGES.includes(key)) return key;
  return Object.prototype.hasOwnProperty.call(PORTAL_PAGE_ALIASES, key) ? PORTAL_PAGE_ALIASES[key] : '';
}
window.resolvePortalPage = resolvePortalPage;
if (typeof window.enterArenaPage !== 'function') window.enterArenaPage = function () {};
if (typeof window.leaveArenaPage !== 'function') window.leaveArenaPage = function () {};
/* 静默对齐云端面板布局；单飞去重与 5 秒节流由 ZyLayoutPrefs.pull 统一负责 */
function pullPortalLayout() {
  if (!window.ZyLayoutPrefs || document.hidden) return;
  if (STATE.view === 'portal' && STATE.lastUser && !STATE.lastUser.is_banned) window.ZyLayoutPrefs.pull('portal');
}
/* 切回窗口时两个事件常接连触发，共用同一节流入口，只会发出一次请求 */
window.addEventListener('focus', pullPortalLayout);
document.addEventListener('visibilitychange', pullPortalLayout);
/* 博弈页顶部的 2 字切换条：首次切页时补建，与摇号页保持同一结构 */
function ensureArenaSwitch() {
  const page = document.getElementById('p-page-arena');
  if (!page || page.querySelector('[data-portal-nav]')) return;
  page.insertAdjacentHTML('afterbegin', '<div class="p-page-head"><div class="rec-seg" role="tablist" aria-label="大厅切换">'
    + '<button type="button" role="tab" data-portal-nav="lottery" aria-controls="p-page-lottery" aria-selected="false">摇号</button>'
    + '<button type="button" role="tab" data-portal-nav="arena" aria-controls="p-page-arena" aria-selected="false">博弈</button>'
    + '</div></div>');
}
function syncPortalSubSwitch(target) {
  ensureArenaSwitch();
  document.querySelectorAll('[data-portal-nav]').forEach(btn => {
    const active = btn.dataset.portalNav === target;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-selected', String(active));
  });
}
/* 进入模型页时静默对齐号池状态；10 秒内的快照直接沿用，同一会话内单飞（与 loadPortal 首屏请求共用 STATE.statusLoading），失败不提示 */
const PORTAL_STATUS_FRESH_MS = 10000;
async function refreshPortalStatusSilent() {
  const session = STATE.sessionSeq;
  if (STATE.view !== 'portal' || STATE.statusLoading?.session === session) return;
  if (STATE.lastStatus && Math.abs(Date.now() - STATE.lastStatusAt) <= PORTAL_STATUS_FRESH_MS) return;
  const loading = { session };
  STATE.statusLoading = loading;
  const isLive = () => STATE.sessionSeq === session && STATE.view === 'portal';
  try {
    const st = await portalRefreshFetch('/api/portal/status', isLive);
    if (st && isLive()) renderStatus(st);
  } catch { /* 保留现有快照，下次进入或手动刷新再试 */ } finally {
    if (STATE.statusLoading === loading) STATE.statusLoading = null;
  }
}
function switchPortalPage(page, updateHash = true) {
  const target = resolvePortalPage(page) || 'lottery';
  const prev = STATE.activePage;
  if (prev === 'arena' && target !== 'arena') { try { window.leaveArenaPage && window.leaveArenaPage(); } catch (e) {} }
  STATE.activePage = target;
  document.querySelectorAll('.p-page').forEach(el => el.classList.toggle('active', el.id === 'p-page-' + target));
  syncPortalSubSwitch(target);
  if (window.PORTAL_TREE_CTRL && typeof window.PORTAL_TREE_CTRL.syncActive === 'function') window.PORTAL_TREE_CTRL.syncActive();
  if (typeof window.syncZyPanelDeck === 'function') window.syncZyPanelDeck({ surface: 'portal', closeMenus: true, clearTemp: Boolean(prev && prev !== target) });
  pullPortalLayout();
  if (updateHash && window.location.hash !== '#' + target) {
    try { window.history.replaceState({}, '', '#' + target); } catch {}
  }
  if (target === 'arena') {
    try { window.enterArenaPage && window.enterArenaPage(); } catch (e) {}
  } else if (target === 'ticket' || target === 'records') {
    /* 沿用当前筛选条件；票仓页每次进入都更新摇号流水，调用页仅首次加载 */
    const needLoad = !REC.loaded || (target === 'ticket' && prev !== 'ticket');
    if (needLoad && !REC.loading) loadRecords();
  } else if (target === 'profile') {
    renderProfileRep();
    refreshLotterySilent();
  } else if (target === 'models') {
    refreshPortalStatusSilent();
  }
}
function renderProfileCard(uname, tierName, avatarUrl) {
  const nameEl = document.getElementById('profName');
  if (nameEl) nameEl.textContent = uname || '社区成员';
  const tierEl = document.getElementById('profTierBadge');
  if (tierEl) tierEl.textContent = tierName || '默认档';
  const isAdmin = Boolean(STATE.lastUser && STATE.lastUser.is_admin === true);
  const anchor = tierEl || nameEl;
  let adminEl = document.getElementById('profAdminBadge');
  if (isAdmin && anchor) {
    if (!adminEl) {
      adminEl = document.createElement('span');
      adminEl.id = 'profAdminBadge';
      adminEl.className = 'badge b-ultra admin-badge';
      adminEl.title = '管理员直通（免闭站与摇号限制）';
      adminEl.textContent = '管理员直通';
      anchor.insertAdjacentElement('afterend', adminEl);
    }
    adminEl.classList.remove('hidden');
  } else if (adminEl) {
    adminEl.classList.add('hidden');
  }
  const av = document.getElementById('profAvatar');
  if (av) {
    const iniChar = escHtml(String(uname || '?').replace(/^[@#]+/, '').trim().slice(0, 1).toUpperCase() || '?');
    av.innerHTML = `<span class="prof-avatar-ini">${iniChar}</span>` + (avatarUrl ? `<img src="${escHtml(avatarUrl)}" alt="" referrerpolicy="no-referrer" data-zy-avatar-img="1" />` : '');
  }
  renderProfileRep();
  /* 登录或刷新身份后，按当前成员重读面板固定偏好 */
  if (typeof window.syncZyPanelDeck === 'function') window.syncZyPanelDeck({ surface: 'portal', closeMenus: true });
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
    el.textContent = `${rep} · ${pity}${my.application_frozen ? ' · 申请窗口已冻结' : ''}`;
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
  /* 未进入门户时不切页，登录后由 loadPortal 读取 hash */
  if (STATE.view !== 'portal') return;
  const page = resolvePortalPage(window.location.hash);
  if (page) switchPortalPage(page);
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
  if (window.PORTAL_TREE_CTRL) window.PORTAL_TREE_CTRL.resetIdle();
}
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape') return;
  const m = document.getElementById('lotApplyModal');
  if (m && m.classList.contains('open')) closeApplyModal();
});
/* 树菜单底座圆点与各节点角标共用的状态 */
function portalBadgeState() {
  const my = (STATE.lottery && STATE.lottery.my_status) || {};
  const stacks = Number(my.penalty_stacks || 0);
  let profile = '';
  if (my.application_frozen) profile = 'err';
  else if (stacks > 0) profile = 'warn';
  else if ((my.appeals || []).some(a => a.status === 'pending')) profile = 'info';
  return { hasGrant: Boolean(my.active_grant), stacks, profile };
}
function syncNavBadges() {
  try { renderProfileRep(); } catch (e) {}
  const { hasGrant, stacks, profile } = portalBadgeState();
  const dot = document.getElementById('portalTreeDot');
  if (dot) {
    /* 底座只显示最高优先级：冻结 > 违约 > 审核中 > 有效饭票 */
    let tone = 'hidden';
    let title = '';
    if (profile === 'err') { tone = 'err'; title = '申请窗口已冻结'; }
    else if (profile === 'warn') { tone = 'warn'; title = '当前 ' + stacks + ' 层违约'; }
    else if (profile === 'info') { tone = 'info'; title = '申诉审核中'; }
    else if (hasGrant) { tone = 'ok'; title = '碗里有有效饭票'; }
    dot.className = 'peer-dot p-base-dot ' + tone;
    dot.title = title;
  }
  if (window.PORTAL_TREE_CTRL) window.PORTAL_TREE_CTRL.render();
}

/* ---------- 管理终端：解锁态、跨端桥接与二次验证弹窗 ---------- */
function portalAdminUnlocked() {
  const t = STATE.adminTerminal;
  if (!t || t.unlocked !== true || t.auth_unavailable === true) return false;
  const exp = Number(t.unlock_expires_at || 0);
  return !(exp > 0) || Date.now() / 1000 < exp;
}
/* 『锁定管理』按钮：首次解锁时才创建，此后仅切换显隐；普通成员的页面中不会出现该节点 */
let PORTAL_ADMIN_LOCKING = false;
function syncPortalAdminLockBtn() {
  const show = STATE.lastUser?.is_admin === true && portalAdminUnlocked();
  let btn = document.getElementById('portalAdminLockBtn');
  if (!btn) {
    const anchor = show ? document.querySelector('#portalAppearSessionCard [data-zy-layout-reset="portal"]') : null;
    if (!anchor) return;
    btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'portalAdminLockBtn';
    btn.className = 'btn btn-ghost btn-sm hidden';
    btn.setAttribute('data-portal-admin-lock', '1');
    btn.textContent = '锁定管理';
    anchor.insertAdjacentElement('afterend', btn);
  }
  btn.disabled = PORTAL_ADMIN_LOCKING;
  btn.classList.toggle('hidden', !show);
}
const PORTAL_LOOPBACK_RE = /^(?:localhost|127(?:\.\d+){3}|\[?::1\]?)$/i;
function isPortalLoopback(host) { return PORTAL_LOOPBACK_RE.test(String(host || '').replace(/\.+$/, '')); }
function portalBaseHost(host) { return host.replace(/\.+$/, '').replace(/^(?:admin|www)\./, ''); }
/* 仅允许站内绝对路径，或同源、已配置管理域、同一父域兄弟主机的 http(s) 地址；回环地址仅限同源；反斜杠与控制字符会被浏览器规范化为其他地址，一并拒绝 */
function portalSafeNavUrl(raw) {
  if (typeof raw !== 'string' || /[\\\u0000-\u001f\u007f]/.test(raw)) return '';
  if (/^\/(?!\/)/.test(raw)) return raw;
  if (!/^https?:\/\/[^/]/i.test(raw)) return '';
  try {
    const here = window.location;
    const url = new URL(raw);
    if (url.username || url.password) return '';
    if (url.origin === here.origin) return raw;
    if (isPortalLoopback(here.hostname) || isPortalLoopback(url.hostname)) return '';
    const secure = url.protocol === 'https:';
    if (!secure && url.protocol !== here.protocol) return '';
    const configured = STATE.adminTerminal && STATE.adminTerminal.admin_login_url;
    if (configured && new URL(configured, here.origin).origin === url.origin) return raw;
    const samePort = !url.port || url.port === here.port;
    return secure && samePort && portalBaseHost(url.hostname) === portalBaseHost(here.hostname) ? raw : '';
  } catch { return ''; }
}
/* 管理后台地址补齐目标页签的 ?tab= 与 #，刷新或后退仍落在同一页；换票等其他地址原样放行 */
function portalAdminNavUrl(raw, targetTab) {
  const safe = portalSafeNavUrl(raw);
  if (!safe || !targetTab) return safe;
  try {
    const url = new URL(safe, window.location.origin);
    if (!/^\/admin(?:\/zy)?\/?$/.test(url.pathname)) return safe;
    url.searchParams.set('tab', targetTab);
    url.hash = targetTab;
    return portalSafeNavUrl(safe.startsWith('/') ? url.pathname + url.search + url.hash : url.href);
  } catch { return ''; }
}
/* 会话已结束或账号已切换时，迟到的管理接口响应一律丢弃 */
function portalAdminStaleGuard() {
  const session = STATE.sessionSeq;
  const user = STATE.lastUser;
  return () => STATE.sessionSeq !== session || STATE.view !== 'portal' || !STATE.adminTerminal
    || !portalSameAccount(user, '', STATE.lastUser, '');
}
async function portalAdminPost(path, body) {
  const r = await fetch(path, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
    body: JSON.stringify(body || {}),
  });
  const parsed = await r.json().catch(() => null);
  const data = parsed && typeof parsed === 'object' ? parsed : {};
  return {
    status: r.status,
    ok: r.ok && Boolean(parsed) && data.ok !== false && data.success !== false,
    codes: [data.code, data.error],
    message: [data.message, data.detail].find(v => typeof v === 'string' && v.trim()) || '',
    data,
  };
}
function portalAdminGate(res) {
  showGateView(res.data.gate || STATE.lastGate, res.data.reason || 'unauthenticated', res.message || '登录态已失效，请重新登录。');
}
/* 认证主站失联只影响管理终端：绝不转登录门禁，门户浏览照常 */
function portalAdminUnavailableText(term) {
  return portalSafeNavUrl((term || STATE.adminTerminal || {}).admin_login_url)
    ? '管理认证主站暂不可用，请稍后重试或使用应急管理域'
    : '管理认证主站暂不可用，请稍后重试或使用本机 SSH 回环应急控制台';
}
/* 单主域模式下发空串，须清除残留的旧管理域地址；字段缺失或地址不安全时保持现状 */
function applyPortalAdminLoginUrl(term, data) {
  if (!('admin_login_url' in data)) return;
  const url = portalSafeNavUrl(data.admin_login_url);
  if (url || data.admin_login_url === '') term.admin_login_url = url;
}
/* 闭站维护同样返回 503，但与认证主站失联无关，须先行判定并退回全屏门禁 */
function isPortalSiteMaintenance(res) { return res.status === 503 && res.codes.includes('site_maintenance'); }
function isPortalAdminUnavailable(res) {
  if (res.codes.includes('site_maintenance')) return false;
  return res.status === 503 || res.codes.includes('cluster_auth_unavailable');
}
/* 推进单调序号并换用新对象，使失联前发出的身份与核验响应自动作废 */
function markPortalAdminUnavailable(data) {
  STATE.adminTerminalAppliedSeq = ++STATE.adminTerminalSeq;
  clearAdminTerminalTimer();
  const next = Object.assign({}, STATE.adminTerminal, { unlocked: false, unlock_expires_at: 0, auth_unavailable: true });
  applyPortalAdminLoginUrl(next, data);
  STATE.adminTerminal = next;
  STATE.adminTerminalCheckedAt = Date.now();
  syncPortalAdminLockBtn();
  window.PORTAL_TREE_CTRL.syncActive();
}
/* 服务端判定租约已失效：推进单调序号并换用新对象，使此前发出的身份与核验响应自动作废 */
function markPortalAdminLocked() {
  STATE.adminTerminalAppliedSeq = ++STATE.adminTerminalSeq;
  clearAdminTerminalTimer();
  STATE.adminTerminal = Object.assign({}, STATE.adminTerminal, { unlocked: false, unlock_expires_at: 0 });
  STATE.adminTerminalCheckedAt = Date.now();
  syncPortalAdminLockBtn();
  window.PORTAL_TREE_CTRL.syncActive();
}
/* 真实交互滑动续期：仅在已解锁且页面可见时静默提交，60 秒节流并单飞；轮询与脚本派发的事件不续期 */
const PORTAL_ADMIN_TOUCH_GAP_MS = 60000;
let PORTAL_ADMIN_TOUCHING = false;
let PORTAL_ADMIN_TOUCHED_AT = 0;
async function touchPortalAdminTerminal(e) {
  if (!e.isTrusted || PORTAL_ADMIN_TOUCHING || PORTAL_ADMIN_LOCKING || document.hidden || !portalAdminUnlocked()
    || Math.abs(Date.now() - PORTAL_ADMIN_TOUCHED_AT) < PORTAL_ADMIN_TOUCH_GAP_MS) return;
  PORTAL_ADMIN_TOUCHING = true;
  PORTAL_ADMIN_TOUCHED_AT = Date.now();
  const isStale = portalAdminStaleGuard();
  const seq = ++STATE.adminTerminalSeq;
  try {
    const res = await portalAdminPost('/api/portal/admin/touch', {});
    if (isStale()) return;
    if (isPortalSiteMaintenance(res)) { enterMaintenanceGate(res.data); return; }
    /* 等待期间已锁定、重新解锁或完成更新的核验时，以较新的状态为准 */
    if (seq < STATE.adminTerminalAppliedSeq) return;
    if (res.ok && Number(res.data.unlock_expires_at) > 0) {
      STATE.adminTerminalAppliedSeq = seq;
      STATE.adminTerminal.unlock_expires_at = Number(res.data.unlock_expires_at);
    } else if (res.status === 401 && res.codes.includes('admin_locked')) markPortalAdminLocked();
  } catch { /* 静默续期失败不打扰用户，下次交互再试 */ } finally { PORTAL_ADMIN_TOUCHING = false; }
}
['pointerdown', 'keydown', 'submit'].forEach(type => document.addEventListener(type, touchPortalAdminTerminal, { capture: true, passive: true }));
let PORTAL_ADMIN_BRIDGING = false;
async function bridgePortalToAdmin(targetTab) {
  if (PORTAL_ADMIN_BRIDGING || !STATE.adminTerminal) return;
  if (portalHasUnsavedChanges() && !confirm('当前页面有未提交的草稿，确认继续前往管理终端吗？')) return;
  PORTAL_ADMIN_BRIDGING = true;
  const isStale = portalAdminStaleGuard();
  try {
    const res = await portalAdminPost('/api/portal/admin/bridge', { target_tab: targetTab });
    if (isStale()) return;
    if (isPortalSiteMaintenance(res)) { enterMaintenanceGate(res.data); return; }
    if (isPortalAdminUnavailable(res)) {
      markPortalAdminUnavailable(res.data);
      showToast(portalAdminUnavailableText());
      openPortalAdminUnlock(targetTab);
      return;
    }
    if (res.status === 401) {
      if (res.codes.includes('admin_locked')) { markPortalAdminLocked(); openPortalAdminUnlock(targetTab); }
      else { portalAdminGate(res); }
      return;
    }
    if (res.status === 403 && res.codes.includes('account_banned')) { await loadPortal(); return; }
    /* 优先同源管理地址，旧服务端仅下发跨子域 bridge_url */
    const url = res.ok ? portalAdminNavUrl(res.data.admin_url || res.data.bridge_url, targetTab) : '';
    if (!url) { showToast(res.message || '打开管理终端失败，请稍后重试'); return; }
    /* 桥接成功即滑动续期；浏览器后退恢复本页时沿用新的到期时间 */
    if (Number(res.data.unlock_expires_at) > 0) STATE.adminTerminal.unlock_expires_at = Number(res.data.unlock_expires_at);
    window.location.assign(url);
  } catch {
    if (!isStale()) showToast('网络错误，请重试');
  } finally { PORTAL_ADMIN_BRIDGING = false; }
}
window.bridgePortalToAdmin = bridgePortalToAdmin;
/* 主动锁定：服务端吊销租约后，『中心』立即回到「用户」终端 */
async function lockPortalAdminTerminal() {
  if (PORTAL_ADMIN_LOCKING || !STATE.adminTerminal) return;
  PORTAL_ADMIN_LOCKING = true;
  syncPortalAdminLockBtn();
  const isStale = portalAdminStaleGuard();
  try {
    const res = await portalAdminPost('/api/portal/admin/lock', {});
    if (isStale()) return;
    if (isPortalSiteMaintenance(res)) { enterMaintenanceGate(res.data); return; }
    if (isPortalAdminUnavailable(res)) {
      markPortalAdminUnavailable(res.data);
      showToast(portalAdminUnavailableText());
      openPortalAdminUnlock();
      return;
    }
    if (!res.ok && !(res.status === 401 && res.codes.includes('admin_locked'))) { showToast('锁定管理失败，请重试'); return; }
    /* 推进单调序号并换用新对象，使锁定前发出的身份与核验响应自动作废 */
    STATE.adminTerminalAppliedSeq = ++STATE.adminTerminalSeq;
    clearAdminTerminalTimer();
    STATE.adminTerminal = Object.assign({}, STATE.adminTerminal);
    STATE.adminTerminal.unlocked = false;
    STATE.adminTerminal.unlock_expires_at = 0;
    STATE.adminTerminalCheckedAt = Date.now();
    syncPortalAdminLockBtn();
    window.PORTAL_TREE_CTRL.syncActive();
    showToast('已锁定管理终端');
  } catch {
    if (!isStale()) showToast('锁定管理失败，请重试');
  } finally { PORTAL_ADMIN_LOCKING = false; syncPortalAdminLockBtn(); }
}
document.addEventListener('click', e => {
  const btn = e.target instanceof Element ? e.target.closest('[data-portal-admin-lock="1"]') : null;
  if (btn && !btn.disabled) lockPortalAdminTerminal();
});
/* 每次打开弹窗生成唯一流程对象；异步回调须核对仍属本轮，才能改动弹窗或跳转 */
let ADMIN_UNLOCK_FLOW = null;
function setPortalAdminUnlockMsg(text, cls) {
  const el = document.getElementById('portalAdminUnlockMsg');
  if (!el) return;
  el.textContent = portalScrubText(text || '');
  el.className = 'p-unlock-msg' + (cls ? ' ' + cls : '');
}
function setPortalAdminUnlockBusy(flow, busy) {
  flow.busy = busy;
  if (ADMIN_UNLOCK_FLOW !== flow) return;
  ['portalAdminUnlockTotpBtn', 'portalAdminUnlockPkBtn'].forEach(id => {
    const btn = document.getElementById(id);
    if (btn) btn.disabled = busy;
  });
}
function renderPortalAdminUnlock() {
  const t = STATE.adminTerminal || {};
  const unavailable = t.auth_unavailable === true;
  const configured = t.two_fa_configured !== false;
  const legacyOnly = t.has_legacy_only_passkey === true;
  /* 旧管理域密钥可能是唯一方式，此时空列表即「无可用方式」；其余缺省情形两种都展示，由服务端裁决 */
  const methods = Array.isArray(t.methods) && (t.methods.length || legacyOnly) ? t.methods : ['totp', 'passkey'];
  const hasTotp = !unavailable && configured && methods.includes('totp');
  const hasPk = !unavailable && configured && !legacyOnly && methods.includes('passkey')
    && Boolean(window.PublicKeyCredential && navigator.credentials);
  const show = (id, on) => {
    const el = document.getElementById(id);
    if (el) el.classList.toggle('hidden', !on);
  };
  show('portalAdminUnlockTotpBox', hasTotp);
  show('portalAdminUnlockPkBtn', hasPk);
  show('portalAdminUnlockOr', hasTotp && hasPk);
  const loginUrl = portalSafeNavUrl(t.admin_login_url);
  let notice = '';
  if (unavailable) notice = portalAdminUnavailableText(t);
  else if (!configured) notice = loginUrl ? '尚未配置二步验证，请先前往管理域完成首次 2FA 初始化' : '尚未配置二步验证，请先通过本机 SSH 回环控制台完成首次 2FA 初始化';
  else if (legacyOnly) notice = loginUrl ? '当前仅存旧管理域 Passkey，请使用 6 位动态验证码解锁，或前往管理域登录后补录父域通行密钥' : '当前仅存旧管理域 Passkey，请使用 6 位动态验证码解锁进入后台，在「安全」页补录当前主域通行密钥';
  const noticeText = document.getElementById('portalAdminUnlockNoticeText');
  if (noticeText) noticeText.textContent = notice;
  show('portalAdminUnlockNotice', Boolean(notice));
  const link = document.getElementById('portalAdminLoginLink');
  if (link) {
    const showLink = Boolean(notice && loginUrl);
    if (showLink) link.href = loginUrl;
    else link.removeAttribute('href');
    link.classList.toggle('hidden', !showLink);
  }
  if (!hasTotp && !hasPk && !notice) setPortalAdminUnlockMsg('当前浏览器不支持可用的验证方式', 'err');
  return { hasTotp, hasPk };
}
/* 弹窗打开期间收到新的管理终端状态：就地重绘；主站恢复且租约仍有效时无需再次验证，直接关闭 */
function refreshPortalAdminUnlock(wasUnavailable) {
  const flow = ADMIN_UNLOCK_FLOW;
  if (!flow || !STATE.adminTerminal) return;
  if (!flow.busy && wasUnavailable !== (STATE.adminTerminal.auth_unavailable === true)) {
    if (portalAdminUnlocked()) { closePortalAdminUnlock(); return; }
    setPortalAdminUnlockMsg('');
  }
  renderPortalAdminUnlock();
}
function openPortalAdminUnlock(pendingTargetTab) {
  const modal = document.getElementById('portalAdminUnlockModal');
  if (!modal || STATE.view !== 'portal' || !STATE.adminTerminal) return;
  if (ADMIN_UNLOCK_FLOW && ADMIN_UNLOCK_FLOW.abort) ADMIN_UNLOCK_FLOW.abort.abort();
  /* 每次新开弹窗默认信任；弹窗已打开时保留用户刚才的选择 */
  const trust = document.getElementById('portalAdminUnlockTrust');
  if (trust && !ADMIN_UNLOCK_FLOW) trust.checked = true;
  const flow = { pendingTargetTab: pendingTargetTab || '', busy: false, abort: null };
  ADMIN_UNLOCK_FLOW = flow;
  const code = document.getElementById('portalAdminUnlockCode');
  if (code) code.value = '';
  setPortalAdminUnlockBusy(flow, false);
  setPortalAdminUnlockMsg('');
  const { hasTotp } = renderPortalAdminUnlock();
  modal.classList.add('open');
  document.documentElement.classList.add('modal-open');
  if (hasTotp && code) setTimeout(() => { if (ADMIN_UNLOCK_FLOW === flow) code.focus(); }, 80);
}
/* 关闭即作废本轮：待跳转目标、验证码与进行中的 Passkey 请求一并清除 */
function closePortalAdminUnlock() {
  const flow = ADMIN_UNLOCK_FLOW;
  if (!flow) return;
  ADMIN_UNLOCK_FLOW = null;
  if (flow.abort) flow.abort.abort();
  const code = document.getElementById('portalAdminUnlockCode');
  if (code) code.value = '';
  setPortalAdminUnlockMsg('');
  const modal = document.getElementById('portalAdminUnlockModal');
  if (modal) modal.classList.remove('open');
  document.documentElement.classList.toggle('modal-open', !!document.querySelector('.p-modal-bg.open'));
  if (window.PORTAL_TREE_CTRL) window.PORTAL_TREE_CTRL.resetIdle();
}
function finishPortalAdminUnlock(flow, data) {
  const current = ADMIN_UNLOCK_FLOW === flow;
  const exp = Number(data.unlock_expires_at || 0);
  /* 推进单调序号并换用新对象，使解锁前发出的身份与核验响应自动作废 */
  STATE.adminTerminalAppliedSeq = ++STATE.adminTerminalSeq;
  clearAdminTerminalTimer();
  STATE.adminTerminal = Object.assign({}, STATE.adminTerminal);
  STATE.adminTerminal.unlocked = true;
  STATE.adminTerminal.auth_unavailable = false;
  STATE.adminTerminal.unlock_expires_at = exp > 0 ? exp : Date.now() / 1000 + 7 * 86400;
  STATE.adminTerminalCheckedAt = Date.now();
  closePortalAdminUnlock();
  syncPortalAdminLockBtn();
  const url = current && flow.pendingTargetTab ? portalAdminNavUrl(data.admin_url || data.bridge_url, flow.pendingTargetTab) : '';
  if (url) { window.PORTAL_TREE_CTRL.syncActive(); window.location.assign(url); return; }
  showToast('管理终端已解锁');
  if (!current) { window.PORTAL_TREE_CTRL.syncActive(); return; }
  PORTAL_TREE_OPEN_ROOT = true;
  try { window.PORTAL_TREE_CTRL.isOpen() ? window.PORTAL_TREE_CTRL.syncActive() : window.PORTAL_TREE_CTRL.open(); } finally { PORTAL_TREE_OPEN_ROOT = false; }
  const adminNode = document.querySelector('#portalTreeStack [data-tree-node="term-admin"]');
  if (adminNode) adminNode.click();
}
/* 解锁失败的统一处理：会话失效转门禁，缺少可用二盾时引导至管理域，其余就地提示 */
async function rejectPortalAdminUnlock(flow, res, fallback) {
  /* 调用方均已核对会话未过期；闭站对整站生效，不受本轮弹窗是否已关闭影响 */
  if (isPortalSiteMaintenance(res)) { enterMaintenanceGate(res.data); return; }
  if (isPortalAdminUnavailable(res)) {
    /* 已关闭或被取代的旧流程不得覆盖更新的解锁结果 */
    if (ADMIN_UNLOCK_FLOW !== flow) return;
    markPortalAdminUnavailable(res.data);
    setPortalAdminUnlockMsg('');
    renderPortalAdminUnlock();
    return;
  }
  /* 验证码错误同样可能返回 401，仅带门禁标识的响应才视为门户登录失效 */
  if (res.status === 401 && (res.data.logged_in === false || res.data.gate || res.data.reason)) { portalAdminGate(res); return; }
  if (res.status === 403 && res.codes.includes('account_banned')) { await loadPortal(); return; }
  if (ADMIN_UNLOCK_FLOW !== flow) return;
  const needSetup = res.status === 403 && res.codes.includes('two_fa_setup_required');
  const legacyOnly = res.status === 409 && res.codes.includes('legacy_passkey_admin_host_only');
  if (needSetup || legacyOnly) {
    if (needSetup) STATE.adminTerminal.two_fa_configured = false;
    else STATE.adminTerminal.has_legacy_only_passkey = true;
    applyPortalAdminLoginUrl(STATE.adminTerminal, res.data);
    setPortalAdminUnlockMsg('');
    renderPortalAdminUnlock();
    return;
  }
  setPortalAdminUnlockMsg(res.message || fallback, 'err');
}
async function submitPortalAdminTotp() {
  const flow = ADMIN_UNLOCK_FLOW;
  const input = document.getElementById('portalAdminUnlockCode');
  if (!flow || flow.busy || !input) return;
  const code = String(input.value || '').replace(/[^0-9]/g, '');
  if (code.length !== 6) { setPortalAdminUnlockMsg('请输入 6 位验证码', 'err'); return; }
  const isStale = portalAdminStaleGuard();
  setPortalAdminUnlockBusy(flow, true);
  setPortalAdminUnlockMsg('验证中...');
  try {
    const res = await portalAdminPost('/api/portal/admin/unlock/totp', {
      code, target_tab: flow.pendingTargetTab || undefined,
      trust_device: Boolean(document.getElementById('portalAdminUnlockTrust')?.checked),
    });
    if (isStale()) return;
    if (res.ok) { finishPortalAdminUnlock(flow, res.data); return; }
    if (ADMIN_UNLOCK_FLOW === flow) input.value = '';
    await rejectPortalAdminUnlock(flow, res, '验证码错误或已过期');
  } catch {
    if (ADMIN_UNLOCK_FLOW === flow) setPortalAdminUnlockMsg('网络错误，请重试', 'err');
  } finally { setPortalAdminUnlockBusy(flow, false); }
}
function portalB64uToBuf(str) {
  let s = String(str || '').replace(/-/g, '+').replace(/_/g, '/');
  while (s.length % 4) s += '=';
  return Uint8Array.from(atob(s), c => c.charCodeAt(0));
}
function portalBufToB64u(buf) {
  if (!buf) return null;
  const bin = Array.from(new Uint8Array(buf), b => String.fromCharCode(b)).join('');
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
async function submitPortalAdminPasskey() {
  const flow = ADMIN_UNLOCK_FLOW;
  if (!flow || flow.busy) return;
  if (!window.PublicKeyCredential || !navigator.credentials) { setPortalAdminUnlockMsg('当前浏览器不支持 Passkey', 'err'); return; }
  const isStale = portalAdminStaleGuard();
  const isDropped = () => isStale() || ADMIN_UNLOCK_FLOW !== flow;
  setPortalAdminUnlockBusy(flow, true);
  setPortalAdminUnlockMsg('请使用设备指纹完成验证...');
  try {
    const opt = await portalAdminPost('/api/portal/admin/unlock/passkey/options', {});
    if (isDropped()) return;
    if (!opt.ok) { await rejectPortalAdminUnlock(flow, opt, 'Passkey 验证失败'); return; }
    const raw = opt.data.publicKey || (opt.data.options && (opt.data.options.publicKey || opt.data.options)) || opt.data;
    const publicKey = Object.assign({}, raw, { challenge: portalB64uToBuf(raw.challenge) });
    if (Array.isArray(raw.allowCredentials)) { publicKey.allowCredentials = raw.allowCredentials.map(c => Object.assign({}, c, { id: portalB64uToBuf(c.id) })); }
    flow.abort = new AbortController();
    const cred = await navigator.credentials.get({ publicKey, signal: flow.abort.signal });
    flow.abort = null;
    if (isDropped()) return;
    if (!cred) { setPortalAdminUnlockMsg('未获取到 Passkey 凭据', 'err'); return; }
    const res = await portalAdminPost('/api/portal/admin/unlock/passkey/verify', {
      credential: {
        id: cred.id, rawId: portalBufToB64u(cred.rawId), type: cred.type,
        response: {
          authenticatorData: portalBufToB64u(cred.response.authenticatorData),
          clientDataJSON: portalBufToB64u(cred.response.clientDataJSON),
          signature: portalBufToB64u(cred.response.signature),
          userHandle: portalBufToB64u(cred.response.userHandle),
        },
      },
      challenge_ticket: opt.data.challenge_ticket,
      target_tab: flow.pendingTargetTab || undefined,
      trust_device: Boolean(document.getElementById('portalAdminUnlockTrust')?.checked),
    });
    if (isStale()) return;
    if (res.ok) finishPortalAdminUnlock(flow, res.data);
    else await rejectPortalAdminUnlock(flow, res, 'Passkey 验证失败');
  } catch (e) {
    if (isDropped()) return;
    const name = e && e.name;
    setPortalAdminUnlockMsg(name === 'NotAllowedError' ? '已取消 Passkey 验证或操作超时' : (name === 'TypeError' ? '网络错误，请重试' : 'Passkey 验证失败'), 'err');
  } finally { flow.abort = null; setPortalAdminUnlockBusy(flow, false); }
}
document.addEventListener('click', e => {
  const modal = document.getElementById('portalAdminUnlockModal');
  if (!modal || !(e.target instanceof Element) || !modal.contains(e.target)) return;
  if (e.target === modal) { closePortalAdminUnlock(); return; }
  const btn = e.target.closest('[data-admin-unlock-action]');
  if (!btn || btn.disabled) return;
  const action = btn.dataset.adminUnlockAction;
  if (action === 'close') closePortalAdminUnlock();
  else if (action === 'totp') submitPortalAdminTotp();
  else if (action === 'passkey') submitPortalAdminPasskey();
});
document.addEventListener('input', e => {
  if (!e.target || e.target.id !== 'portalAdminUnlockCode') return;
  const v = String(e.target.value || '').replace(/[^0-9]/g, '').slice(0, 6);
  if (v !== e.target.value) e.target.value = v;
  if (v.length === 6) submitPortalAdminTotp();
});
/* 捕获阶段处理：解锁弹窗位于最上层，同一次 Escape 不得连带关闭其下的报名弹窗 */
document.addEventListener('keydown', e => {
  if (!ADMIN_UNLOCK_FLOW) return;
  if (e.key === 'Escape') { e.stopPropagation(); closePortalAdminUnlock(); }
  else if (e.key === 'Enter' && e.target && e.target.id === 'portalAdminUnlockCode') { e.preventDefault(); submitPortalAdminTotp(); }
}, true);
/* 切回窗口时静默核验解锁态：他处锁定、解锁或续期后，『中心』归属随服务端立即对齐。切回时多个事件接连触发，由单飞与短节流合并，节流期内的核验延后补做一次而不丢弃；force 仅认布尔 true，事件对象不算 */
const ADMIN_TERMINAL_GAP_MS = 1500;
let ADMIN_TERMINAL_CHECKING = false;
let ADMIN_TERMINAL_RECHECK = false;
let ADMIN_TERMINAL_TIMER = 0;
function clearAdminTerminalTimer() { clearTimeout(ADMIN_TERMINAL_TIMER); ADMIN_TERMINAL_TIMER = 0; }
async function recheckPortalAdminTerminal(force) {
  const terminal = STATE.adminTerminal;
  if (STATE.view !== 'portal' || document.hidden || !terminal
    || STATE.lastUser?.is_admin !== true || STATE.lastUser?.is_banned) return;
  const expired = terminal.unlocked === true && !portalAdminUnlocked();
  if (expired) {
    terminal.unlocked = false;
    syncPortalAdminLockBtn();
    window.PORTAL_TREE_CTRL.syncActive();
  }
  /* 在途快照可能早于本次核验的时点，结束后补查一次 */
  if (ADMIN_TERMINAL_CHECKING) { ADMIN_TERMINAL_RECHECK = true; return; }
  /* 二次验证提交中不并发核验，其结果会直接更新解锁态 */
  if (ADMIN_UNLOCK_FLOW && ADMIN_UNLOCK_FLOW.busy) return;
  const elapsed = Math.abs(Date.now() - STATE.adminTerminalCheckedAt);
  if (force !== true && !expired && elapsed < ADMIN_TERMINAL_GAP_MS) {
    if (!ADMIN_TERMINAL_TIMER) {
      ADMIN_TERMINAL_TIMER = setTimeout(() => {
        ADMIN_TERMINAL_TIMER = 0;
        recheckPortalAdminTerminal(true);
      }, ADMIN_TERMINAL_GAP_MS - elapsed);
    }
    return;
  }
  clearAdminTerminalTimer();
  ADMIN_TERMINAL_CHECKING = true;
  const adminReqSeq = ++STATE.adminTerminalSeq;
  const session = STATE.sessionSeq;
  const isLive = () => STATE.sessionSeq === session && STATE.view === 'portal';
  try {
    const me = await portalRefreshFetch('/api/portal/me', isLive);
    if (!me) return;
    if (me.user_state === 'banned') { showBannedSession(me); return; }
    if (!me.logged_in || !me.user) { showGateView(me.gate, me.reason, me.message); return; }
    /* 等待期间已有更新的状态落地（刷新、锁定或重新解锁）时，不得用这份快照覆盖 */
    if (adminReqSeq < STATE.adminTerminalAppliedSeq) return;
    /* 其他标签页已换号：旧账号的解锁态不再可信，直接收回管理节点 */
    syncAdminTerminal(portalSameAccount(STATE.lastUser, '', me.user, '') ? me : {}, adminReqSeq);
  } catch { /* 网络异常时保留现状，下次切回窗口再核验 */ } finally {
    ADMIN_TERMINAL_CHECKING = false;
    if (ADMIN_TERMINAL_RECHECK) { ADMIN_TERMINAL_RECHECK = false; recheckPortalAdminTerminal(true); }
  }
}
window.recheckPortalAdminTerminal = recheckPortalAdminTerminal;
window.addEventListener('focus', recheckPortalAdminTerminal);
window.addEventListener('pageshow', recheckPortalAdminTerminal);
document.addEventListener('visibilitychange', recheckPortalAdminTerminal);

/* ---------- 全视口树菜单（用户终端 / 管理终端） ---------- */
const PORTAL_HALL_GROUP = {
  id: 'grp-hall', label: '大厅', icon: '<path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V21h14V9.5"/><path d="M10 21v-6h4v6"/>',
  children: [
    { id: 'leaf-lottery', label: '摇号', tab: 'lottery', icon: '<path d="M4 11h16v3a6 6 0 0 1-6 6h-4a6 6 0 0 1-6-6z"/><path d="M2 11h20M9 7c0-1 1-1 1-2M14 7c0-1 1-1 1-2"/>' },
    { id: 'leaf-models', label: '模型', tab: 'models', icon: '<path d="m12 3 8 4.5v9L12 21l-8-4.5v-9z"/><path d="m4 7.5 8 4.5 8-4.5M12 12v9"/>' },
    { id: 'leaf-guide', label: '指南', tab: 'guide', icon: '<path d="M12 7v14"/><path d="M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z"/>' },
  ],
};
const PORTAL_CENTER_LEAVES = [
  { id: 'leaf-ticket', label: '票仓', tab: 'ticket', icon: '<path d="M3 8a2 2 0 0 0 2-2h14a2 2 0 0 0 2 2v2a2 2 0 0 0 0 4v2a2 2 0 0 0-2 2H5a2 2 0 0 0-2-2v-2a2 2 0 0 0 0-4z"/><path d="M13 6v12"/>' },
  { id: 'leaf-profile', label: '我的', tab: 'profile', icon: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="10" r="3"/><path d="M6.5 19a6 6 0 0 1 11 0"/>' },
];
/* 博弈与调用记录不单列菜单项：停留在这两页时，高亮所属的主入口 */
const PORTAL_TREE_PARENT_TAB = { arena: 'lottery', records: 'profile' };
/* 分组与图标须与管理后台 ADM_TREE_SCHEMA / ADM_TAB_ICONS 保持同构；后台叶节点经桥接跨文档直达 */
const PORTAL_ADMIN_GROUPS = [
  {
    id: 'grp-core', label: '核心', icon: '<path d="m12 3 9 5-9 5-9-5z"/><path d="m3 13 9 5 9-5"/>',
    children: [
      { id: 'leaf-accounts', label: '号池', action: 'admin-bridge', targetTab: 'accounts', icon: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>' },
      { id: 'leaf-keys', label: '密钥', action: 'admin-bridge', targetTab: 'keys', icon: '<circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6"/><path d="m15.5 7.5 3 3L22 7l-3-3"/>' },
      { id: 'leaf-quotas', label: '票务', action: 'admin-bridge', targetTab: 'quotas', icon: '<rect x="4" y="4" width="16" height="16" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 2v2M15 2v2M9 20v2M15 20v2M20 9h2M20 14h2M2 9h2M2 14h2"/>' },
    ],
  },
  {
    id: 'grp-net', label: '网络', icon: '<circle cx="12" cy="5" r="2.5"/><circle cx="5" cy="19" r="2.5"/><circle cx="19" cy="19" r="2.5"/><path d="M12 7.5V13M12 13l-5.4 3.9M12 13l5.4 3.9"/>',
    children: [
      { id: 'leaf-mihomo', label: '代理', action: 'admin-bridge', targetTab: 'mihomo', icon: '<circle cx="12" cy="12" r="10"/><path d="M2 12h20"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/>' },
      { id: 'leaf-monitor', label: '节点', action: 'admin-bridge', targetTab: 'monitor', icon: '<path d="M3 3v18h18"/><path d="m19 9-5 5-4-4-3 3"/>' },
    ],
  },
  {
    id: 'grp-record', label: '记录', icon: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>',
    children: [
      { id: 'leaf-logs', label: '日志', action: 'admin-bridge', targetTab: 'logs', icon: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M16 13H8M16 17H8M10 9H8"/>' },
      { id: 'leaf-audit', label: '审计', action: 'admin-bridge', targetTab: 'audit', icon: '<rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 4V3h6v1"/><path d="m9 13 2 2 4-4"/>' },
    ],
  },
  {
    id: 'grp-site', label: '站点', icon: '<path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V21h14V9.5"/><path d="M10 21v-6h4v6"/>',
    children: [
      { id: 'leaf-settings', label: '设置', action: 'admin-bridge', targetTab: 'settings', icon: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1 7 17M17 7l2.1-2.1"/>' },
    ],
  },
];
const PORTAL_SECURITY_LEAF = {
  id: 'leaf-admin-security', label: '安全', action: 'admin-bridge', targetTab: 'admin-security',
  icon: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><rect x="9" y="10.5" width="6" height="5" rx="1"/><path d="M10.5 10.5V9a1.5 1.5 0 0 1 3 0v1.5"/>',
};
function portalCenterGroup(enabled, children) {
  return {
    id: 'grp-center', label: '中心', icon: '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="11" r="2"/><path d="M6 16a3 3 0 0 1 6 0M15 10h3M15 14h3"/>',
    enabled, children,
  };
}
/* 『中心』全局唯一，仅挂载在已解锁的最高权限终端下；普通成员的树中不含任何管理节点 */
function buildPortalTreeNodes() {
  const isAdmin = Boolean(STATE.lastUser?.is_admin === true && STATE.adminTerminal);
  const unlocked = isAdmin && portalAdminUnlocked();
  const centerInUser = !unlocked && window.resolveZyCenterOwner(['user']) === 'user';
  const nodes = [{
    id: 'term-user', label: '用户', kind: 'terminal',
    icon: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    children: [PORTAL_HALL_GROUP, portalCenterGroup(centerInUser, PORTAL_CENTER_LEAVES)],
  }];
  if (unlocked) {
    const centerInAdmin = window.resolveZyCenterOwner(['user', 'admin']) === 'admin';
    nodes.push({
      id: 'term-admin', label: '管理', kind: 'terminal',
      icon: '<path d="M4 7h9M19 7h1M4 17h1M11 17h9"/><circle cx="16" cy="7" r="3"/><circle cx="8" cy="17" r="3"/>',
      children: PORTAL_ADMIN_GROUPS.concat(portalCenterGroup(centerInAdmin, PORTAL_CENTER_LEAVES.concat(PORTAL_SECURITY_LEAF))),
    });
  } else if (isAdmin) {
    nodes.push({
      id: 'term-admin', label: '管理', kind: 'terminal', action: 'admin-unlock', title: '管理（需二次验证解锁）',
      icon: '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/><path d="M12 15v2"/>',
    });
  }
  return nodes;
}
let PORTAL_TREE_OPEN_ROOT = false;
window.PORTAL_TREE_CTRL = window.createZyTreeMenu({
  menu: 'portalTreeMenu', stack: 'portalTreeStack', base: 'portalTreeBaseBtn',
  surface: 'portal', surfaceBreakpoint: 859,
  pinScope: () => {
    if (STATE.view !== 'portal' || !STATE.lastUser || STATE.lastUser.is_banned) return '';
    const k = window.ZyLayoutPrefs && typeof window.ZyLayoutPrefs.subjectKey === 'function' ? window.ZyLayoutPrefs.subjectKey('portal') : '';
    return k && k !== 'user:anon' ? k : '';
  },
  nodes: buildPortalTreeNodes,
  getActiveTab: () => (PORTAL_TREE_OPEN_ROOT ? '' : (PORTAL_TREE_PARENT_TAB[STATE.activePage] || STATE.activePage || 'lottery')),
  onSelect: node => { switchPortalPage(node.tab); window.scrollTo(0, 0); },
  onAction: node => {
    if (node.action === 'admin-unlock') {
      openPortalAdminUnlock();
      /* 上次判定为主站失联时，再次点击即重新核验（只读，不续期），恢复后弹窗自动重绘 */
      if (STATE.adminTerminal?.auth_unavailable === true) recheckPortalAdminTerminal(true);
      return null;
    }
    if (node.action === 'admin-bridge') return bridgePortalToAdmin(node.targetTab);
    return null;
  },
  onRefresh: () => portalGlobalRefresh(),
  saveDisabled: true,
  isBusy: () => Boolean(STATE.refreshBusy),
  opIds: { refresh: 'portalTreeRefreshBtn', save: 'portalTreeSaveBtn', back: 'portalTreeBackBtn' },
  getItemBadgeHtml: node => {
    const { hasGrant, stacks, profile } = portalBadgeState();
    if (node.id === 'grp-center') {
      const agg = profile || (hasGrant ? 'ok' : '');
      return agg ? '<span class="p-tree-dot ' + agg + '"></span>' : '';
    }
    if (node.tab === 'ticket') return hasGrant ? '<span class="p-tree-dot ok"></span>' : '';
    if (node.tab === 'profile') {
      if (profile === 'err') return '<span class="p-tree-pill err">冻结</span>';
      if (profile === 'warn') return '<span class="p-tree-pill warn tnum">' + stacks + '层</span>';
      if (profile === 'info') return '<span class="p-tree-pill info">审中</span>';
    }
    return '';
  },
  getTitle: node => {
    const { hasGrant, stacks, profile } = portalBadgeState();
    const repText = profile === 'err' ? '申请窗口已冻结' : (profile === 'warn' ? '当前 ' + stacks + ' 层违约' : (profile === 'info' ? '申诉审核中' : ''));
    if (node.tab === 'ticket') return hasGrant ? '票仓（碗里有有效饭票）' : '票仓';
    if (node.tab === 'profile') return profile === 'err' ? '我的（申请窗口已冻结）' : (profile === 'warn' ? '我的（当前 ' + stacks + ' 层违约）' : (profile === 'info' ? '我的（申诉审核中）' : '我的'));
    if (node.id === 'grp-center') {
      const detail = repText || (hasGrant ? '碗里有有效饭票' : '');
      return detail ? '中心（' + detail + '）' : '中心';
    }
    return node.title || node.label;
  },
});
window.resetPortalTreeMenu = function () {
  /* 必须最先清空身份：reset 期间 pinScope 才会返回空串，上一位成员的钉住与固定偏好不会带入下个会话 */
  STATE.lastUser = null;
  clearAdminTerminalTimer();
  closePortalAdminUnlock();
  syncPortalAdminLockBtn();
  const dot = document.getElementById('portalTreeDot');
  if (dot) { dot.className = 'peer-dot p-base-dot hidden'; dot.title = ''; }
  window.PORTAL_TREE_CTRL.reset();
  if (typeof window.syncZyPanelDeck === 'function') window.syncZyPanelDeck({ surface: 'portal', closeMenus: true, clearTemp: true });
};
if (typeof window.initZyPanelDeck === 'function') window.initZyPanelDeck();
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
const KEY_DESTROYED_TEXT = '已销毁（空窗保护中 · 旧 Key 已全节点失效，额度与饭票安全保留）';
function setKeyBtnState(id, show) {
  const b = document.getElementById(id);
  if (!b) return;
  b.classList.toggle('hidden', !show);
  b.disabled = !show;
  b.setAttribute('aria-disabled', show ? 'false' : 'true');
}
function renderKeyStateUI() {
  const destroyed = STATE.keyDestroyed === true;
  const disp = document.getElementById('myKeyDisplay');
  if (disp) disp.textContent = destroyed ? KEY_DESTROYED_TEXT : (STATE.showKey ? STATE.rawKey : STATE.maskedKey);
  setKeyBtnState('keyToggleBtn', !destroyed);
  setKeyBtnState('keyCopyBtn', !destroyed);
  const regen = document.getElementById('keyRegenBtn');
  if (regen) {
    regen.className = destroyed ? 'btn btn-primary btn-sm' : 'btn btn-tonal btn-sm';
    regen.textContent = '重新生成';
    regen.disabled = false;
    regen.classList.remove('hidden');
  }
  const badge = document.getElementById('keyStatusBadge');
  if (badge) {
    badge.className = destroyed ? 'badge b-warn' : 'badge b-primary';
    badge.textContent = destroyed ? '空窗保护' : '隐私隔离';
  }
}
let KEY_OP_BUSY = false;
async function portalKeyRequest(path, failMsg) {
  if (KEY_OP_BUSY) return null;
  KEY_OP_BUSY = true;
  const session = STATE.sessionSeq;
  const userBefore = STATE.lastUser;
  const subjBefore = window.ZyLayoutPrefs && typeof window.ZyLayoutPrefs.subjectKey === 'function' ? window.ZyLayoutPrefs.subjectKey('portal') : '';
  /* 原地换票不会递增 sessionSeq，须同时用 core.js 的统一规则比对账号 */
  const isStale = () => {
    const subjNow = window.ZyLayoutPrefs && typeof window.ZyLayoutPrefs.subjectKey === 'function' ? window.ZyLayoutPrefs.subjectKey('portal') : '';
    return STATE.sessionSeq !== session || STATE.view !== 'portal'
      || !portalSameAccount(userBefore, subjBefore, STATE.lastUser, subjNow);
  };
  try {
    const r = await fetch(path, { method: 'POST', headers: { 'Accept': 'application/json' } });
    const j = await r.json().catch(() => ({}));
    /* 会话已结束或账号已切换时丢弃响应，避免明文 Key 与错误提示串到其他账号 */
    if (isStale()) return null;
    if (r.status === 503 && j?.error === 'site_maintenance') { enterMaintenanceGate(j); return null; }
    if (r.status === 401) { showGateView(STATE.lastGate, j.reason || 'unauthenticated', j.message || '登录态已失效，请重新登录。'); return null; }
    if (r.status === 403 && j.error === 'account_banned') { await loadPortal(); return null; }
    if (!r.ok || !j.ok || !j.key) { showToast(j.message || j.detail || failMsg); return null; }
    return j;
  } catch {
    if (!isStale()) showToast('网络错误，请重试');
    return null;
  } finally { KEY_OP_BUSY = false; }
}
async function destroyKey() {
  if (STATE.keyDestroyed) return;
  if (!confirm('确认销毁你的专属 Key？旧 Key 将在全部节点立即失效，进入空窗保护；今日额度与饭票保留，可随时重新生成。')) return;
  const j = await portalKeyRequest('/api/portal/destroy-key', '销毁失败，请稍后重试');
  if (!j) return;
  STATE.keyDestroyed = true;
  STATE.rawKey = '';
  STATE.maskedKey = j.key.key_preview || '';
  STATE.showKey = false;
  if (typeof window.resetV1ModelsProbe === 'function') window.resetV1ModelsProbe();
  renderKeyStateUI();
  showToast('Key 已销毁，需要时可重新生成');
}
async function regenerateKey() {
  const tip = STATE.keyDestroyed
    ? '确认重新生成专属 Key？生成后请同步更新酒馆配置。'
    : '确认重新生成专属 Key？旧 Key 会立即失效，今日已用次数不变。';
  if (!confirm(tip)) return;
  const j = await portalKeyRequest('/api/portal/regenerate-key', '重新生成失败，请稍后重试');
  if (!j) return;
  STATE.keyDestroyed = Boolean(j.key.destroyed);
  STATE.rawKey = j.key.key_value || '';
  STATE.maskedKey = j.key.key_preview || 'sk-••••••••';
  STATE.showKey = true;
  if (typeof window.resetV1ModelsProbe === 'function') window.resetV1ModelsProbe();
  renderKeyStateUI();
  showToast('已生成新 Key，请同步更新酒馆配置');
}
window.destroyKey = destroyKey;
window.regenerateKey = regenerateKey;
window.rotateKey = regenerateKey;
