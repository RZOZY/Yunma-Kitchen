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
};

const WARN_REASONS = new Set([
  'guild_revoked', 'role_required', 'role_blocked', 'not_in_guild',
  'guild_pending', 'guild_muted', 'oauth_cancelled', 'invalid_oauth_state', 'rate_limited',
]);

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
  const hm = STATE.resetHm || '16:00';
  const t = document.getElementById('ticketResetHint');
  if (t) t.textContent = `北京时间 ${hm} 刷新`;
}
function fmtLocalTime(ts) {
  return fmtBjtDateTime(ts);
}

function switchView(view) {
  document.getElementById('bootView').classList.toggle('hidden', view !== 'boot');
  document.getElementById('gateView').classList.toggle('hidden', view !== 'gate');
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
  const g = gate || STATE.lastGate || {};
  STATE.lastGate = g;
  STATE.activation = null;
  STATE.rawKey = '';
  STATE.maskedKey = '';

  const title = g.site_title || '雲妈小锅饭';
  document.getElementById('gateTitle').textContent = title;
  document.title = title;

  const gname = g.discord_guild_name || '类脑ΟΔΥΣΣΕΙΑ';
  document.getElementById('gateGuildName').textContent = gname;

  const cycleDays = Number(g.activation_cycle_days ?? 7);
  document.getElementById('gateCycleRule').textContent = cycleDays > 0
    ? `饭票每 ${cycleDays} 天在门户一键续期一次，续期不改变你的 API Key。`
    : '当前无需定期续期饭票，验证通过即可长期使用。';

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
  const canLogin = configured && !maintClosed;
  loginBtn.classList.toggle('disabled', !canLogin);
  loginBtn.setAttribute('aria-disabled', canLogin ? 'false' : 'true');
  if (canLogin) loginBtn.removeAttribute('tabindex');
  else loginBtn.setAttribute('tabindex', '-1');
  if (loginSpan) loginSpan.textContent = maintClosed ? '技术性闭站维护中' : '用 Discord 验证类脑身份进入';
  document.getElementById('gateFootHint').textContent = maintClosed
    ? '维护期间已中签未用额度自动豁免违规审计'
    : (configured ? '通过 OAuth2 安全授权进入' : '等待管理员配置 Discord OAuth2');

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
  STATE.showKey = !STATE.showKey;
  document.getElementById('myKeyDisplay').textContent = STATE.showKey ? STATE.rawKey : STATE.maskedKey;
}

function renderActivationCard() {
  const act = STATE.activation;
  const card = document.getElementById('activationCard');
  const lifeBadge = document.getElementById('lifetimeTicketBadge');
  const svcDot = document.getElementById('serviceDot');
  const expBanner = document.getElementById('expiredQuickBanner');

  if (!act || !act.required) {
    card.classList.add('hidden');
    if (expBanner) expBanner.classList.add('hidden');
    lifeBadge.classList.remove('hidden');
    svcDot.className = 'dot-st dot-ok';
    svcDot.textContent = '运行中';
    syncNavBadges();
    return;
  }

  lifeBadge.classList.add('hidden');
  card.classList.remove('hidden');
  const active = Boolean(act.active);
  if (expBanner) expBanner.classList.toggle('hidden', active);
  const rem = Math.max(0, Number(act.remaining_seconds || 0));
  const untilStr = fmtLocalTime(act.activated_until);
  const cycleDays = Number(act.cycle_days || 7);

  card.classList.toggle('expired', !active);
  const titleEl = document.getElementById('ticketTitle');
  const badgeEl = document.getElementById('ticketBadge');
  const cdEl = document.getElementById('ticketCountdown');
  const noteEl = document.getElementById('ticketNote');
  const btnEl = document.getElementById('activateBtn');

  if (active) {
    titleEl.textContent = '饭票有效中';
    badgeEl.className = rem < 86400 ? 'badge b-warn tnum' : 'badge b-primary tnum';
    badgeEl.textContent = rem < 86400 ? '即将到期' : `周期 ${cycleDays} 天`;
    cdEl.textContent = `剩余 ${fmtDurationDHM(rem)}${untilStr ? ` · 至 ${untilStr}` : ''}`;
    noteEl.textContent = '续期会实时复核类脑身份并刷新有效期，不会改变你的 API Key，无需修改酒馆配置。';
    btnEl.textContent = '一键续期饭票';
    svcDot.className = 'dot-st dot-ok';
    svcDot.textContent = '运行中';
  } else {
    titleEl.textContent = '饭票已待续期，当前酒馆调用已暂停';
    badgeEl.className = 'badge b-err tnum';
    badgeEl.textContent = '待续期';
    cdEl.textContent = untilStr ? `已于 ${untilStr} 到期 · 点击右侧按钮立即恢复` : '点击右侧按钮核验身份并激活饭票';
    noteEl.textContent = '续期成功后酒馆立刻恢复调用；不会改变你的 API Key，无需修改酒馆配置。';
    btnEl.textContent = '立即续期恢复';
    svcDot.className = 'dot-st dot-err';
    svcDot.textContent = '待续期';
  }
  syncNavBadges();
}

