__THEME_WIDGET_JS__
window.zySetAccent = window.zySetAccent || window.setEggAccent;
window.zySetTheme = window.zySetTheme || window.setEggTheme;
function toggleAppearPop(force) {
  const pop = document.getElementById('appearPop');
  const btn = document.getElementById('appearBtn');
  if (!pop || !btn) return;
  const open = typeof force === 'boolean' ? force : pop.classList.contains('hidden');
  pop.classList.toggle('hidden', !open);
  btn.classList.toggle('active', open);
  btn.setAttribute('aria-expanded', open ? 'true' : 'false');
}
document.addEventListener('click', e => {
  const wrap = document.getElementById('appearWrap');
  if (wrap && !wrap.contains(e.target)) toggleAppearPop(false);
});
document.addEventListener('keydown', e => { if (e.key === 'Escape') toggleAppearPop(false); });

const STATE = {
  rawKey: '',
  maskedKey: '',
  showKey: false,
  keyDestroyed: false,
  resetSec: 0,
  activation: null,
  baseOrigin: window.location.origin,
  lastGate: null,
  lottery: null,
  selectedBucketId: '',
  selectedQuota: 10,
  lotPollTimer: null,
  lotWindowRemSec: 0,
  lotNextOpenSec: 0,
  appealDraft: '',
  banInfo: null,
  banRemSec: 0,
};

const REASON_MESSAGES = {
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
};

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

function showToast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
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

function switchView(view) {
  document.getElementById('bootView').classList.toggle('hidden', view !== 'boot');
  document.getElementById('gateView').classList.toggle('hidden', view !== 'gate');
  const bv = document.getElementById('bannedView');
  if (bv) bv.classList.toggle('hidden', view !== 'banned');
  document.getElementById('portalView').classList.toggle('hidden', view !== 'portal');
}

function renderGateAlert(reason, message) {
  const el = document.getElementById('gateAlert');
  const text = (message || '').trim() || REASON_MESSAGES[reason] || '';
  if (!text) {
    el.classList.add('hidden');
    el.innerHTML = '';
    return;
  }
  const isWarn = WARN_REASONS.has(reason);
  el.className = `notice ${isWarn ? 'notice-warn' : 'notice-err'}`;
  const icon = isWarn
    ? '<svg viewBox="0 0 24 24"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>'
    : '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>';
  el.innerHTML = `${icon}<span>${escHtml(text)}</span>`;
}

function showGateView(gate, reason, message) {
  stopLotteryPoll();
  const mockBar = document.getElementById('portalMockBar');
  if (mockBar) { mockBar.classList.add('hidden'); mockBar.replaceChildren(); }
  document.body.classList.remove('has-mock-bar');
  document.documentElement.style.removeProperty('--mock-bar-h');
  const g = gate || STATE.lastGate || {};
  STATE.lastGate = g;
  STATE.activation = null;
  STATE.rawKey = '';
  STATE.maskedKey = '';
  STATE.showKey = false;
  STATE.keyDestroyed = false;

  const title = g.site_title || '雲妈小锅饭';
  document.getElementById('gateTitle').textContent = title;
  document.title = title;

  const gname = g.discord_guild_name || '类脑ΟΔΥΣΣΕΙΑ';
  document.getElementById('gateGuildName').textContent = gname;

  const cycleEl = document.getElementById('gateCycleRule');
  if (cycleEl) cycleEl.textContent = '每次登录仅7天有效';
  renderAnnouncementCard(document.getElementById('gateAnnouncementBox'), g.active_announcement);

  const loginBtn = document.getElementById('gateLoginBtn');
  const loginSpan = loginBtn ? loginBtn.querySelector('span') : null;
  const loginUrl = g.login_url || '/auth/discord/login';
  loginBtn.href = loginUrl.includes('?') ? loginUrl : `${loginUrl}?return_to=/portal`;
  const configured = g.discord_configured !== false;
  const maintClosed = Boolean(g.maintenance_closed);
  const maintMsg = String(g.maintenance_message || '').trim() || '雲妈小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！';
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
  if (loginSpan) loginSpan.textContent = (maintClosed && configured) ? '管理员维护通道登录' : '用 Discord 验证类脑身份进入';
  document.getElementById('gateFootHint').textContent = !configured
    ? '等待管理员配置 Discord OAuth2'
    : (maintClosed ? '闭站维护期间仅开放管理员登录' : '通过 OAuth2 安全授权进入');

  // Only show alert when explicit reason/error comes from URL or non-trivial 401 reason
  if (reason === 'unauthenticated') {
    renderGateAlert('', '');
  } else {
    renderGateAlert(reason || '', message || '');
  }

  switchView('gate');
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
  const svcDot = document.getElementById('serviceDot');
  if (lifeBadge) {
    lifeBadge.textContent = (STATE.lastUser && STATE.lastUser.is_admin === true) ? '管理员直通' : '7 天登录租约';
    lifeBadge.classList.remove('hidden');
  }
  if (svcDot) {
    svcDot.className = 'dot-st dot-ok';
    svcDot.textContent = '运行中';
  }
  syncNavBadges();
}
