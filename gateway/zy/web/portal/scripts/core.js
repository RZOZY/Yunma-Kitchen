__THEME_WIDGET_JS__
window.zySetAccent = window.zySetAccent || window.setEggAccent;
window.zySetTheme = window.zySetTheme || window.setEggTheme;

const STATE = {
  view: 'boot',
  /* 会话代数：退出、失效或封禁时递增，迟到的异步响应据此丢弃 */
  sessionSeq: 0,
  refreshBusy: false,
  rawKey: '',
  maskedKey: '',
  showKey: false,
  keyDestroyed: false,
  resetSec: 0,
  activation: null,
  baseOrigin: window.location.origin,
  lastGate: null,
  /* 最近一次 /api/portal/status 快照及其落地时刻（毫秒） */
  lastStatus: null,
  lastStatusAt: 0,
  lottery: null,
  selectedBucketId: '',
  selectedQuota: 10,
  /* 摇号写操作代数：任何写操作开始与快照写回时递增，早于它发出的 GET 一律丢弃 */
  lotStateEpoch: 0,
  lotGetSeq: 0,
  lotAppliedGetSeq: 0,
  lotApplyBusy: false,
  /* 报名草稿所属锅次；reconfirm 取 '' / 'window' / 'pool' / 'acked'（已提示，仅保留文案） */
  draftWindowKey: '',
  lotDraftReconfirm: '',
  lotDraftClamped: false,
  lotRangeDrag: false,
  lotPollTimer: null,
  lotWindowRemSec: 0,
  lotNextOpenSec: 0,
  appealDraft: '',
  banInfo: null,
  banRemSec: 0,
  /* 管理终端解锁态：仅未封禁管理员由 /api/portal/me 下发，其余身份恒为 null */
  adminTerminal: null,
  adminTerminalCheckedAt: 0,
  /* 管理终端代际与已落地序号：任意 /me 请求与本地锁定/解锁共用单调序号，旧响应绝不覆盖新状态 */
  adminTerminalSeq: 0,
  adminTerminalAppliedSeq: 0,
  logoutBusy: false,
};

const REASON_MESSAGES = Object.assign(Object.create(null), {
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
  lease_expired: '7 天登录租约已到期，请重新使用 Discord 登录即可恢复调用。',
  permanent_banned: '你的账号累计封禁已达 3 次，已被永久禁入本站。',
  user_blacklisted: '该账号已被列入站点禁入名单，拒绝进入站点。',
});

/* reason 可能来自 URL：只认自有字符串条目，其余一律返回空串 */
function getReasonMessage(reason) {
  if (typeof reason !== 'string' || !Object.prototype.hasOwnProperty.call(REASON_MESSAGES, reason)) return '';
  const text = REASON_MESSAGES[reason];
  return typeof text === 'string' ? text : '';
}

const WARN_REASONS = new Set([
  'guild_revoked', 'role_required', 'role_blocked', 'not_in_guild',
  'guild_pending', 'guild_muted', 'oauth_cancelled', 'invalid_oauth_state', 'rate_limited',
]);

/* ==================== 公告卡片：单色线性情绪图标（与管理后台 1:1）+ 严格 WebP 校验 + 安全 DOM 构建 ==================== */
function annSvg(paths) { return `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true">${paths}</svg>`; }
const ANN_SVG_ICONS = {
  sparkle: { label: '闪耀', svg: annSvg('<path d="M12 3v4M12 17v4M3 12h4M17 12h4"/><path d="m12 8 1.2 2.8L16 12l-2.8 1.2L12 16l-1.2-2.8L8 12l2.8-1.2z"/>') },
  bell: { label: '提醒', svg: annSvg('<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/>') },
  coffee: { label: '休憩', svg: annSvg('<path d="M17 8h1a4 4 0 1 1 0 8h-1"/><path d="M3 8h14v9a4 4 0 0 1-4 4H7a4 4 0 0 1-4-4z"/><path d="M6 2v2M10 2v2M14 2v2"/>') },
  heart: { label: '温暖', svg: annSvg('<path d="M19 14c1.5-1.5 3-3.2 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.8 0-3 .5-4.5 2-1.5-1.5-2.7-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4 3 5.5l7 7z"/>') },
  moon: { label: '夜间', svg: annSvg('<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9z"/>') },
  shield: { label: '守护', svg: annSvg('<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/>') },
  zap: { label: '加速', svg: annSvg('<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>') },
  gift: { label: '福利', svg: annSvg('<rect x="3" y="8" width="18" height="4" rx="1"/><path d="M12 8v13M19 12v7a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-7"/><path d="M7.5 8a2.5 2.5 0 0 1 0-5C10 3 12 8 12 8s2-5 4.5-5a2.5 2.5 0 0 1 0 5"/>') },
};
const ANN_WEBP_RE = /^data:image\/webp;base64,[A-Za-z0-9+/]+={0,2}$/;
const ANN_WEBP_PREFIX = 'data:image/webp;base64,';
/* 合法返回精确解码字节数，否则 0 */
function annValidWebp(dataUrl) {
  if (typeof dataUrl !== 'string' || !ANN_WEBP_RE.test(dataUrl)) return 0;
  const b64 = dataUrl.slice(ANN_WEBP_PREFIX.length);
  if (b64.length % 4 !== 0) return 0;
  let bin;
  try { bin = atob(b64); } catch { return 0; }
  const bytes = bin.length;
  if (bytes < 12 || bytes > 65536) return 0;
  if (bin.slice(0, 4) !== 'RIFF' || bin.slice(8, 12) !== 'WEBP') return 0;
  return bytes;
}
/* 仅消费新版 active_announcement 对象；不再回退旧版 site_announcement 纯文本 */
function renderAnnouncementCard(boxEl, activeAnn) {
  if (!boxEl) return;
  while (boxEl.firstChild) boxEl.removeChild(boxEl.firstChild);
  const ann = (activeAnn && typeof activeAnn === 'object') ? activeAnn : null;
  const text = String((ann && ann.text) || '').trim();
  const img = ann && annValidWebp(ann.image_webp) ? ann.image_webp : '';
  if (!text && !img) {
    boxEl.classList.add('hidden');
    return;
  }
  const moodType = ann ? String(ann.mood_type || 'none') : 'none';
  const moodValue = ann ? String(ann.mood_value || '') : '';
  if (moodType === 'svg' && Object.prototype.hasOwnProperty.call(ANN_SVG_ICONS, moodValue)) {
    const mood = document.createElement('div');
    mood.className = 'ann-mood ann-mood-svg';
    mood.title = ANN_SVG_ICONS[moodValue].label;
    /* 仅插入字典内静态 SVG 常量，mood_value 只用于白名单键查找 */
    mood.innerHTML = ANN_SVG_ICONS[moodValue].svg;
    boxEl.appendChild(mood);
  } else if (moodType === 'kaomoji' && moodValue) {
    const mood = document.createElement('div');
    mood.className = 'ann-mood';
    const kao = document.createElement('span');
    kao.className = 'ann-mood-kao';
    kao.textContent = moodValue.slice(0, 32);
    mood.appendChild(kao);
    boxEl.appendChild(mood);
  }
  if (img) {
    const im = document.createElement('img');
    im.className = 'ann-img';
    im.alt = '公告配图';
    im.decoding = 'async';
    im.src = img;
    boxEl.appendChild(im);
  }
  if (text) {
    const t = document.createElement('div');
    t.className = 'ann-text';
    t.textContent = text;
    boxEl.appendChild(t);
  }
  boxEl.classList.remove('hidden');
}

function escHtml(s) {
  return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function portalScrubText(s) {
  return String(s == null ? '' : s).replace(/(^|[^\d])\d{15,22}(?!\d)/g, '$1***');
}

function showToast(msg) {
  const el = document.getElementById('toast');
  const clean = String(msg ?? '').replace(/(^|[^\d])\d{15,22}(?!\d)/g, '$1***');
  el.textContent = clean;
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
  const t = document.getElementById('ticketResetHint');
  if (t) t.textContent = `北京时间 ${STATE.resetHm || '16:00'} 刷新`;
}
function fmtLocalTime(ts) {
  return fmtBjtDateTime(ts);
}

/* 申诉草稿可能含原始数字 ID，离开门户视图时一并清空内存与输入框 */
function clearPortalAppealDrafts() {
  STATE.appealDraft = '';
  const ar = document.getElementById('appealReasonInput');
  if (ar) { ar.value = ''; ar.defaultValue = ''; }
  const ba = document.getElementById('banAppealInput');
  if (ba) { ba.value = ''; ba.defaultValue = ''; }
}

/* 离开门户文档前的草稿检查：打开中的报名弹窗，或非空的申诉理由 */
function portalHasUnsavedChanges() {
  const apply = document.getElementById('lotApplyModal');
  if (apply && apply.classList.contains('open')) return true;
  return ['appealReasonInput', 'banAppealInput'].some(id => {
    const el = document.getElementById(id);
    return Boolean(el && String(el.value || '').trim());
  });
}
window.portalHasUnsavedChanges = portalHasUnsavedChanges;

function switchView(view) {
  STATE.view = view;
  /* gate、banned、boot 均不保留申诉草稿，并立即收起树菜单、清空计时器与钉住标记 */
  if (view !== 'portal') {
    clearPortalAppealDrafts();
    if (window.PORTAL_TREE_CTRL && typeof window.PORTAL_TREE_CTRL.reset === 'function') window.PORTAL_TREE_CTRL.reset();
  } else if (window.PORTAL_TREE_CTRL && typeof window.PORTAL_TREE_CTRL.resetIdle === 'function') {
    /* reset 不留计时器，进入门户时须重新开始闲置半隐计时 */
    window.PORTAL_TREE_CTRL.resetIdle();
  }
  document.getElementById('bootView').classList.toggle('hidden', view !== 'boot');
  document.getElementById('gateView').classList.toggle('hidden', view !== 'gate');
  const bv = document.getElementById('bannedView');
  if (bv) bv.classList.toggle('hidden', view !== 'banned');
  document.getElementById('portalView').classList.toggle('hidden', view !== 'portal');
}

function renderGateAlert(reason, message) {
  const el = document.getElementById('gateAlert');
  const rawText = (typeof message === 'string' ? message.trim() : '') || getReasonMessage(reason);
  const text = portalScrubText(rawText);
  if (!text) {
    el.classList.add('hidden');
    el.innerHTML = '';
    return;
  }
  const isWarn = typeof reason === 'string' && WARN_REASONS.has(reason);
  el.className = `notice ${isWarn ? 'notice-warn' : 'notice-err'}`;
  const icon = isWarn
    ? '<svg viewBox="0 0 24 24"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>'
    : '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>';
  el.innerHTML = `${icon}<span>${escHtml(text)}</span>`;
}

const GATE_RULE_PATHS = new Map([
  ['shield', 'M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z'],
  ['lock', 'M5 11h14a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2zM7 11V7a5 5 0 0 1 10 0v4'],
  ['clock', 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 6v6l4 2'],
  ['spark', 'M10 3l2.5 6.5L19 12l-6.5 2.5L10 21l-2.5-6.5L1 12l6.5-2.5zM19 2v6M16 5h6'],
]);

function renderGateRules(rules) {
  const list = document.getElementById('gateRulesList');
  list.replaceChildren();
  for (const rule of Array.isArray(rules) ? rules : []) {
    if (!rule || rule.enabled === false || typeof rule.text !== 'string' || !rule.text.trim()) continue;
    const row = document.createElement('div');
    row.className = 'gate-rule';
    const icon = document.createElement('span');
    icon.className = 'gate-rule-ic';
    icon.setAttribute('aria-hidden', 'true');
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    const path = document.createElementNS(svg.namespaceURI, 'path');
    path.setAttribute('d', GATE_RULE_PATHS.get(rule.icon) || GATE_RULE_PATHS.get('shield'));
    svg.appendChild(path);
    icon.appendChild(svg);
    const label = document.createElement('span');
    label.textContent = rule.text;
    row.append(icon, label);
    list.appendChild(row);
    if (list.childElementCount === 6) break;
  }
  list.parentElement.classList.toggle('hidden', !list.childElementCount);
}

/* 清空上一账号的摇号草稿、博弈缓存、调用筛选与残留业务节点；序号类字段只增不减 */
function clearPortalSessionData() {
  STATE.adminTerminal = null;
  STATE.adminTerminalCheckedAt = 0;
  STATE.lastStatus = null;
  STATE.lastStatusAt = 0;
  STATE.lotStateEpoch++;
  STATE.lottery = null;
  STATE.selectedBucketId = '';
  STATE.selectedQuota = 10;
  STATE.draftWindowKey = '';
  STATE.lotDraftReconfirm = '';
  STATE.lotDraftClamped = false;
  STATE.lotRangeDrag = false;
  STATE.lotApplyBusy = false;
  STATE.profileTitle = '';
  if (typeof window.resetArenaState === 'function') window.resetArenaState();
  if (typeof window.resetV1ModelsProbe === 'function') window.resetV1ModelsProbe();
  if (typeof REC !== 'undefined') {
    REC.seq++;
    /* 被作废的请求不会再复位加载标记，此处一并清除，保证重新进入时能再次加载 */
    REC.loading = false;
    REC.loaded = false;
    REC.data = null;
    REC.note = '';
    REC.range = 'current_cycle';
    REC.status = 'all';
    REC.protocol = '';
    REC.model = '';
    REC.q = '';
    REC.limit = REC_PAGE_SIZE;
    clearTimeout(_recSearchTimer);
    _recSearchTimer = null;
  }
  const search = document.getElementById('recSearch');
  if (search) search.value = '';
  ['recSearchClear', 'recModelRow', 'recMoreWrap', 'recNotice'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.classList.add('hidden');
  });
  [
    'lotApplyBox', 'recList', 'recLotList', 'recStats', 'recActiveChips', 'recNotice',
    'recStatusSeg', 'recRangePills', 'recModelPills',
    'arenaConsoleBody', 'arenaPeersBody', 'arenaHeadMeta', 'arenaPeersMeta',
  ].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.replaceChildren();
  });
}

/* 会话切换统一收尾：作废在途响应、停止轮询、复位树菜单、关闭弹窗并释放滚动锁 */
function resetPortalSession() {
  STATE.sessionSeq++;
  STATE.adminTerminalAppliedSeq = ++STATE.adminTerminalSeq;
  /* 须早于清空身份：未送出的面板布局变更不得带入下个会话 */
  if (window.ZyLayoutPrefs) window.ZyLayoutPrefs.abortPending('portal');
  stopLotteryPoll();
  if (STATE.activePage === 'arena') window.leaveArenaPage();
  if (typeof resetPortalTreeMenu === 'function') resetPortalTreeMenu();
  document.querySelectorAll('.p-modal-bg.open').forEach(m => m.classList.remove('open'));
  document.documentElement.classList.remove('modal-open');
  clearPortalSessionData();
  clearPortalAppealDrafts();
}

function showGateView(gate, reason, message) {
  const sessionEnded = STATE.view === 'portal' || STATE.view === 'banned';
  resetPortalSession();
  const g = gate || STATE.lastGate || {};
  STATE.lastGate = g;
  STATE.activation = null;
  STATE.rawKey = '';
  STATE.maskedKey = '';
  STATE.showKey = false;
  STATE.keyDestroyed = false;
  /* 会话结束时同步清掉 DOM 中可能已显示的明文 Key，仅清 STATE 不会更新页面节点 */
  const keyDisplay = document.getElementById('myKeyDisplay');
  if (keyDisplay) keyDisplay.textContent = 'sk-••••••••';
  const keyEl = document.getElementById('apiKeyText');
  if (keyEl) keyEl.textContent = '••••••••••••••••••••••••••••••••';
  const keyBox = document.getElementById('apiKeyBox');
  if (keyBox) keyBox.classList.add('hidden');

  const title = g.site_title || '雲猫小锅饭';
  document.getElementById('gateTitle').textContent = title;
  document.title = title;

  const subtitle = document.getElementById('gateSubtitle');
  subtitle.textContent = String(g.gate_subtitle || '').trim();
  subtitle.classList.toggle('hidden', !subtitle.textContent);
  renderGateRules(g.gate_rules);
  renderAnnouncementCard(document.getElementById('gateAnnouncementBox'), g.active_announcement);

  const loginBtn = document.getElementById('gateLoginBtn');
  const loginSpan = loginBtn ? loginBtn.querySelector('span') : null;
  /* 仅允许同源绝对路径；反斜杠与控制字符会被浏览器规范化为跨域地址，一并拒绝 */
  const rawLoginUrl = g.login_url;
  const loginUrl = typeof rawLoginUrl === 'string'
    && rawLoginUrl.startsWith('/')
    && !rawLoginUrl.startsWith('//')
    && !/[\\\u0000-\u001f]|javascript:/i.test(rawLoginUrl)
    ? rawLoginUrl : '/auth/discord/login';
  loginBtn.href = loginUrl.includes('?') ? loginUrl : `${loginUrl}?return_to=/portal`;
  const configured = g.discord_configured !== false;
  const maintClosed = Boolean(g.maintenance_closed);
  const maintMsg = String(g.maintenance_message || '').trim() || '雲猫小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！';
  STATE.maintenanceClosed = maintClosed;
  STATE.maintenanceMessage = maintMsg;
  const gMaintBox = document.getElementById('gateMaintenanceBox');
  const gMaintMsg = document.getElementById('gateMaintenanceMsg');
  if (gMaintBox) gMaintBox.classList.toggle('hidden', !maintClosed);
  if (gMaintMsg) gMaintMsg.textContent = maintMsg;
  /* 闭站维护期间保留可点击的管理员登录通道 */
  const canLogin = configured;
  loginBtn.classList.toggle('disabled', !canLogin);
  if (canLogin) {
    loginBtn.removeAttribute('aria-disabled');
    loginBtn.removeAttribute('tabindex');
  } else {
    loginBtn.setAttribute('aria-disabled', 'true');
    loginBtn.setAttribute('tabindex', '-1');
  }
  if (loginSpan) loginSpan.textContent = maintClosed ? '管理员维护通道登录'
    : (g.gate_login_btn_text || '用 Discord 验证类脑身份进入');
  document.getElementById('gateFootHint').textContent = !configured
    ? '等待管理员配置 Discord OAuth2'
    : (maintClosed ? '闭站维护期间仅开放管理员登录' : (g.gate_foot_hint ?? '通过 OAuth2 安全授权进入'));

  // Only show alert when explicit reason/error comes from URL or non-trivial 401 reason
  if (reason === 'unauthenticated') {
    renderGateAlert('', '');
  } else {
    renderGateAlert(reason || '', message || '');
  }

  switchView('gate');
  if (sessionEnded) void refreshSessionGate(reason, message);
}

/* 刷新失败时抛错；会话已变更或已转入门禁 / 封禁视图时返回 null */
async function portalRefreshFetch(path, isLive) {
  const response = await fetch(path, { cache: 'no-store' });
  const data = await response.json().catch(() => null);
  if (!isLive()) return null;
  if (response.status === 401) {
    const reason = data?.reason || 'unauthenticated';
    showGateView(data?.gate || STATE.lastGate, reason, data?.message || getReasonMessage(reason) || '登录态已失效，请重新登录。');
    return null;
  }
  if (response.status === 403 && data?.error === 'account_banned') {
    await loadPortal();
    return null;
  }
  /* 闭站维护：立即退回全屏门禁，不在门户内停留 */
  if (response.status === 503 && data?.error === 'site_maintenance') {
    showGateView(Object.assign({}, STATE.lastGate, { maintenance_closed: true, maintenance_message: data?.message || STATE.maintenanceMessage }), 'site_maintenance', '');
    return null;
  }
  if (!response.ok || !data || data.ok === false) throw new Error(data?.message || '');
  if (path === '/api/portal/status') {
    STATE.lastStatus = data;
    STATE.lastStatusAt = Date.now();
  }
  return data;
}

/* 账号主体只认 u_ 加 16 位十六进制；anon、user:anon 等占位一律视为缺失 */
const PORTAL_VALID_SUBJ_RE = /^(?:user:)?u_[0-9a-f]{16}$/;
function portalNormSubject(raw) {
  const s = typeof raw === 'string' ? raw.trim() : '';
  if (!PORTAL_VALID_SUBJ_RE.test(s)) return '';
  return s.startsWith('user:') ? s : 'user:' + s;
}
/* 账号比对用的身份串：依次取有效主体、member_ref、用户名；展示名可重复，不作依据，全部缺失时返回空串 */
function portalUserIdentity(user, liveSubj) {
  const subject = portalNormSubject(liveSubj) || portalNormSubject(user && user.prefs_subject);
  if (subject) return subject;
  if (user && typeof user.member_ref === 'string' && user.member_ref.trim()) return 'ref:' + user.member_ref.trim();
  if (user && typeof user.username === 'string' && user.username.trim()) return 'uname:' + user.username.trim().toLowerCase();
  return '';
}
/* 任一侧缺少可靠身份时按已切换处理，仅同一用户对象视为同一账号 */
function portalSameAccount(prevUser, prevSubj, nextUser, nextSubj) {
  const a = portalUserIdentity(prevUser, prevSubj);
  const b = portalUserIdentity(nextUser, nextSubj);
  if (a && b) return a === b;
  return Boolean(prevUser && prevUser === nextUser);
}
window.portalUserIdentity = portalUserIdentity;
window.portalSameAccount = portalSameAccount;

async function refreshTicketPage(isLive, onSessionAdvance) {
  /* 先核验身份：封禁或失效时不再请求其余接口 */
  const keyBefore = STATE.rawKey;
  const adminReqSeq = ++STATE.adminTerminalSeq;
  const me = await portalRefreshFetch('/api/portal/me', isLive);
  if (!me) return;
  if (me.user_state === 'banned') { showBannedSession(me); return; }
  if (!me.logged_in || !me.user || !me.key) { showGateView(me.gate, me.reason, me.message); return; }
  /* 身份同步与 Key 覆盖保护相互独立：账号已切换时，即使 Key 操作在途也必须整体换成新账号 */
  const prevUser = STATE.lastUser;
  const prevSubj = window.ZyLayoutPrefs ? window.ZyLayoutPrefs.subjectKey('portal') : '';
  STATE.lastUser = me.user;
  const nextSubj = window.ZyLayoutPrefs ? window.ZyLayoutPrefs.subjectKey('portal') : '';
  const identityChanged = !portalSameAccount(prevUser, prevSubj, me.user, nextSubj);
  if (identityChanged) {
    /* 账号已原地切换：递增会话代际并复位旧账号提交忙碌态，彻底作废旧账号所有在途状态/摇号/退票/博弈请求 */
    const nextSession = ++STATE.sessionSeq;
    if (typeof onSessionAdvance === 'function') onSessionAdvance(nextSession);
    isLive = () => STATE.sessionSeq === nextSession && STATE.view === 'portal';
    STATE.lotApplyBusy = false;
    if (typeof window.resetArenaState === 'function') window.resetArenaState();
    if (typeof window.bumpLotStateEpoch === 'function') window.bumpLotStateEpoch();
    /* 渲染新身份前清空旧账号的申诉草稿、调用检索与筛选、摇号状态及连接实测结果 */
    const wasUnlocked = portalAdminUnlocked();
    clearPortalSessionData();
    clearPortalAppealDrafts();
    if (typeof window.resetV1ModelsProbe === 'function') window.resetV1ModelsProbe();
    /* 旧账号的管理解锁态已清除，菜单须先退回当前页所在层级 */
    if (wasUnlocked && window.PORTAL_TREE_CTRL) window.PORTAL_TREE_CTRL.syncActive();
    /* 饭票、信誉与横幅节点同步换成新账号快照，后续接口失败时也不残留旧账号内容 */
    renderLotterySnapshot(me.lottery || null);
    renderStandingNotice(me.standing_notice || me.lottery?.my_status?.standing_notice || null);
  }
  /* 同一账号刷新期间 Key 被重新生成或销毁时，不用旧快照覆盖新 Key；管理终端解锁态统一受单调序号保护 */
  if (identityChanged || (!KEY_OP_BUSY && STATE.rawKey === keyBefore)) {
    renderConnectInfo(me, { adminReqSeq });
  } else {
    syncAdminTerminal(me, adminReqSeq);
    if (window.ZyLayoutPrefs && me.layout_prefs) window.ZyLayoutPrefs.applySnapshot('portal', me.layout_prefs);
    if (window.PORTAL_TREE_CTRL && typeof window.PORTAL_TREE_CTRL.syncIdentity === 'function') window.PORTAL_TREE_CTRL.syncIdentity();
  }
  const lotTok = window.beginLotGet();
  const results = await Promise.allSettled([
    portalRefreshFetch('/api/portal/lottery', isLive).then(lot => {
      /* 刷新期间发生过写操作、或更晚的读取已先落地时，不得用这份快照覆盖 */
      if (!lot || !isLive() || !window.commitLotGet(lotTok)) return;
      renderMyTicketSection(lot);
      syncNavBadges();
    }),
    portalRefreshFetch('/api/portal/status', isLive).then(st => {
      if (st && isLive()) renderStatus(st);
    }),
    loadRecords(),
  ]);
  const failed = results.find(r => r.status === 'rejected');
  if (failed) throw failed.reason;
}

async function portalGlobalRefresh() {
  if (STATE.refreshBusy || STATE.view !== 'portal') return;
  const page = STATE.activePage;
  let session = STATE.sessionSeq;
  const isLive = () => STATE.sessionSeq === session && STATE.view === 'portal';
  const syncBusy = busy => {
    STATE.refreshBusy = busy;
    if (window.PORTAL_TREE_CTRL) window.PORTAL_TREE_CTRL.syncOps();
  };
  syncBusy(true);
  try {
    if (page === 'arena') {
      await loadArenaData(false);
    } else if (page === 'ticket') {
      await refreshTicketPage(isLive, nextSeq => { session = nextSeq; });
    } else if (page === 'records') {
      await loadRecords();
    } else if (page === 'models') {
      const st = await portalRefreshFetch('/api/portal/status', isLive);
      if (st && isLive()) renderStatus(st);
    } else if (page === 'guide') {
      /* 指南正文为静态内容，仅静默对齐当量、审计阈值与收回时刻；单个接口失败不影响另一个，也不提示 */
      const lotTok = window.beginLotGet();
      await Promise.allSettled([
        portalRefreshFetch('/api/portal/lottery', isLive).then(lot => {
          if (!lot || !isLive() || !window.commitLotGet(lotTok)) return;
          renderLotteryHall(lot);
          syncNavBadges();
        }),
        portalRefreshFetch('/api/portal/status', isLive).then(st => {
          if (st && isLive()) renderStatus(st);
        }),
      ]);
    } else if (page === 'lottery' || page === 'profile') {
      const lotTok = window.beginLotGet();
      const data = await portalRefreshFetch('/api/portal/lottery', isLive);
      if (!data || STATE.activePage !== page || !window.commitLotGet(lotTok)) return;
      if (page === 'lottery') {
        renderLotteryHall(data);
      } else {
        renderReputationSection(data);
        renderProfileRep();
      }
      syncNavBadges();
    }
  } catch (e) {
    /* 网络或解析异常只给统一提示，仅透传服务端返回的 message */
    const serverMsg = e && e.name === 'Error' ? e.message : '';
    if (isLive() && STATE.activePage === page) showToast(serverMsg || '刷新失败，请稍后重试');
  } finally {
    syncBusy(false);
  }
}

function renderHeroEndpoint(origin) {
  const el = document.getElementById('heroEndpointDisplay');
  const m = String(origin || '').match(/^(https?:\/\/)(.+)$/i);
  if (!m) { el.textContent = origin + '/v1'; return; }
  el.innerHTML = `<span class="ep-proto">${escHtml(m[1])}</span><span>${escHtml(m[2])}</span><span class="ep-path">/v1</span>`;
}

function toggleKeyMask() {
  if (STATE.keyDestroyed) return;
  STATE.showKey = !STATE.showKey;
  document.getElementById('myKeyDisplay').textContent = STATE.showKey ? STATE.rawKey : STATE.maskedKey;
}

function renderActivationCard() {
  const lifeBadge = document.getElementById('lifetimeTicketBadge');
  if (lifeBadge) {
    lifeBadge.textContent = (STATE.lastUser && STATE.lastUser.is_admin === true) ? '管理员直通' : '7 天登录租约';
    lifeBadge.classList.remove('hidden');
  }
}

/* ==================== 门户静态视图中央事件委托：仅在此单次注册，动作一律走显式白名单 ==================== */
/* error 事件不冒泡，须在捕获阶段监听；头像加载失败时移除图片，露出底层首字 */
document.addEventListener('error', (e) => {
  const t = e.target;
  if (t && t.matches && t.matches('img[data-zy-avatar-img]')) t.remove();
}, true);

/* 在弹窗内按下、拖到遮罩才松开时，浏览器会把 click 派发给遮罩，须按落点排除以免误关 */
let _portalPointerDownEl = null;
document.addEventListener('pointerdown', (e) => { _portalPointerDownEl = e.target; }, { capture: true, passive: true });
document.addEventListener('mousedown', (e) => { _portalPointerDownEl = e.target; }, { capture: true, passive: true });

document.addEventListener('click', (e) => {
  const downEl = _portalPointerDownEl;
  _portalPointerDownEl = null;
  const target = e.target instanceof Element ? e.target : null;
  if (!target) return;
  /* 遮罩仅在按下与点击目标均是遮罩自身时关闭，弹窗内部点击或拖出不关闭 */
  const backdropEl = target.closest('[data-portal-backdrop]');
  if (backdropEl && e.target === backdropEl) {
    if (downEl && downEl !== backdropEl) return;
    switch (backdropEl.dataset.portalBackdrop) {
      case 'lotApplyModal': closeApplyModal(); break;
      default: break;
    }
    return;
  }
  /* 页顶 2 字切换条：点击后原按钮随旧页隐藏，键盘操作时把焦点交给新页的当前项 */
  const navEl = target.closest('[data-portal-nav]');
  if (navEl) {
    const byKeyboard = navEl.matches(':focus-visible');
    switchPortalPage(navEl.dataset.portalNav);
    if (byKeyboard) document.querySelector('.p-page.active [data-portal-nav].active')?.focus({ preventScroll: true });
    return;
  }
  const actionEl = target.closest('[data-portal-action]');
  if (!actionEl) return;
  switch (actionEl.dataset.portalAction) {
    case 'logout': logoutPortal(); break;
    case 'submit-ban-appeal': submitBanAppeal(); break;
    case 'rec-search-clear': clearRecSearch(); break;
    case 'rec-load-more': loadMoreRecords(); break;
    case 'copy-base-url': copyText(document.getElementById('oaiBaseUrl').textContent, '已复制 OpenAI 兼容接口地址'); break;
    case 'key-toggle': toggleKeyMask(); break;
    case 'key-copy': copyText(STATE.rawKey, '已复制个人 API Key'); break;
    case 'key-regen': regenerateKey(); break;
    default: break;
  }
});

document.addEventListener('input', (e) => {
  const inputEl = e.target instanceof Element ? e.target.closest('[data-portal-input]') : null;
  if (!inputEl) return;
  switch (inputEl.dataset.portalInput) {
    case 'rec-search': onRecSearchInput(inputEl.value); break;
    default: break;
  }
});
