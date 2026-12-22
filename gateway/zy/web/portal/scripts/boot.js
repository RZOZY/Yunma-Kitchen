async function logoutPortal() {
  stopLotteryPoll();
  try {
    await fetch('/auth/discord/logout', { method: 'POST', headers: { 'Accept': 'application/json' } });
  } catch {}
  showToast('已退出登录');
  await loadPortal();
}

function syncCountdownText() {
  const cd = fmtCountdown(STATE.resetSec);
  const rc = document.getElementById('resetCountdown');
  if (rc) rc.textContent = `北京时间 ${STATE.resetHm || '16:00'} 刷新 · 剩余 ${cd}`;
  const hc = document.getElementById('heroCountdown');
  if (hc) hc.textContent = cd;
}

function renderStatus(stRes) {
  if (stRes.site_title) {
    document.getElementById('siteTitle').textContent = stRes.site_title;
    const mobTitle = document.getElementById('siteTitleMob');
    if (mobTitle) mobTitle.textContent = stRes.site_title;
    document.title = stRes.site_title;
  }
  const maintClosed = Boolean(stRes.maintenance_closed);
  const maintMsg = String(stRes.maintenance_message || '').trim() || '雲妈小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！';
  STATE.maintenanceClosed = maintClosed;
  STATE.maintenanceMessage = maintMsg;
  const pMaintBox = document.getElementById('portalMaintenanceBox');
  const pMaintMsg = document.getElementById('portalMaintenanceMsg');
  if (pMaintBox) pMaintBox.classList.toggle('hidden', !maintClosed);
  if (pMaintMsg) pMaintMsg.textContent = maintMsg;
  if (STATE.lottery) { try { renderLotteryApplyBox(); } catch {} }
  const ab = document.getElementById('announcementBox');
  if (stRes.site_announcement) {
    ab.innerHTML = `<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg><span>${escHtml(stRes.site_announcement)}</span>`;
    ab.classList.remove('hidden');
  } else {
    ab.classList.add('hidden');
  }
  if (stRes.public_base_url) STATE.baseOrigin = stRes.public_base_url.replace(/\/+$/, '');
  document.getElementById('oaiBaseUrl').textContent = `${STATE.baseOrigin}/v1`;
  document.getElementById('gemBaseUrl').textContent = STATE.baseOrigin;
  renderHeroEndpoint(STATE.baseOrigin);

  STATE.resetSec = Number(stRes.seconds_until_reset ?? STATE.resetSec ?? 0);
  STATE.resetHm = getBjtResetHm(stRes);
  syncResetHmLabels();
  syncCountdownText();

  const poolModels = stRes.buckets || [];
  const okCount = poolModels.filter(m => m.health !== 'cooldown').length;
  const bmEl = document.getElementById('heroBucketMetric');
  if (bmEl) bmEl.textContent = `${okCount} / ${poolModels.length}`;
  const pctValues = poolModels.map(m => m.pool_remaining_pct).filter(v => v != null).map(Number);
  const ppEl = document.getElementById('heroPoolPct');
  if (ppEl) ppEl.textContent = pctValues.length
    ? Math.round(pctValues.reduce((a, b) => a + b, 0) / pctValues.length) + '%'
    : '--%';
}

async function loadPortal() {
  switchView('boot');
  const urlParams = new URLSearchParams(window.location.search);
  const urlReason = urlParams.get('reason') || '';
  const urlError = urlParams.get('error') || '';
  const loginOk = urlParams.get('login') === 'success';

  // 1) Strict Gate Handshake: only call /api/portal/me first.
  let meStatus = 0;
  let meRes = {};
  try {
    const r = await fetch('/api/portal/me', { cache: 'no-store' });
    meStatus = r.status;
    meRes = await r.json().catch(() => ({}));
  } catch {
    showGateView(STATE.lastGate, 'discord_api_error', '无法连接门户服务，请稍后刷新重试。');
    return;
  }

  // 2) HTTP 401 or not logged_in -> render full-screen Gate View in-place (never call /api/portal/status).
  const gateReason = urlReason || meRes.reason || 'unauthenticated';
  const gateMsg = urlError || (urlReason ? REASON_MESSAGES[urlReason] : (meRes.reason && meRes.reason !== 'unauthenticated' ? meRes.message : ''));
  if (meStatus === 401 || !meRes.logged_in || !meRes.user) {
    showGateView(meRes.gate, gateReason, gateMsg);
    return;
  }

  // 2b) Banned within 7-day appeal window -> dedicated banned view (no key, never call /api/portal/status).
  if (meRes.user_state === 'banned') {
    stopLotteryPoll();
    STATE.lastUser = meRes.user;
    STATE.rawKey = '';
    STATE.maskedKey = '';
    if (loginOk || urlReason || urlError) window.history.replaceState({}, '', window.location.pathname);
    renderBannedView(meRes);
    switchView('banned');
    return;
  }
  STATE.banInfo = null;
  STATE.banRemSec = 0;

  // 2c) Logged in but no key issued -> gate view.
  if (!meRes.key) {
    showGateView(meRes.gate, gateReason, gateMsg);
    return;
  }

  // 3) Clean OAuth query params once inside authenticated portal.
  if (loginOk || urlReason || urlError) {
    window.history.replaceState({}, '', window.location.pathname);
    if (loginOk) showToast('欢迎回来！饭票已为你刷新');
  }

  // Populate authenticated user, key, activation, and personal quota.
  STATE.lastUser = meRes.user;
  STATE.lastQuota = meRes.quota || {};
  STATE.activation = meRes.activation || null;
  STATE.rawKey = meRes.key.key_value || '';
  STATE.maskedKey = meRes.key.key_preview || 'sk-••••••••';
  STATE.showKey = false;
  STATE.resetSec = Number((meRes.quota && meRes.quota.seconds_until_reset) || 0);
  if (meRes.quota && (meRes.quota.reset_bjt_hm || meRes.quota.seconds_until_reset)) { STATE.resetHm = getBjtResetHm(meRes.quota); syncResetHmLabels(); }

  document.getElementById('myKeyDisplay').textContent = STATE.maskedKey;
  const uname = meRes.user.global_name || meRes.user.username || '社区成员';
  const tierName = (meRes.quota && meRes.quota.tier_name) || meRes.user.tier_name || '默认档';
  const rpm = (meRes.quota && meRes.quota.rpm_limit) ?? '--';
  const isAdmin = meRes.user.is_admin === true;
  const adminBadgeHtml = isAdmin ? '<span class="badge b-ultra admin-badge" title="免闭站与摇号直通特权">管理员直通</span>' : '';
  document.getElementById('userMeta').innerHTML = `${escHtml(`${uname} · 档位 ${tierName} · 限速 ${rpm} 次/分`)}${adminBadgeHtml ? ` ${adminBadgeHtml}` : ''}`;
  renderProfileCard(uname, tierName, meRes.user.avatar_url);

  const avatarEl = meRes.user.avatar_url
    ? `<img class="user-avatar" src="${escHtml(meRes.user.avatar_url)}" alt="" />`
    : `<span class="user-avatar">${escHtml(String(uname).slice(0, 1).toUpperCase())}</span>`;
  document.getElementById('headerActions').innerHTML = `
    <span class="user-chip" title="${escHtml(uname)}">${avatarEl}<span class="user-chip-name">${escHtml(uname)}</span></span>${adminBadgeHtml}
    <button class="btn btn-ghost btn-sm" type="button" onclick="logoutPortal()">退出</button>`;

  const dailyUsed = (meRes.quota && meRes.quota.daily_total_used) ?? 0;
  const lifeUsed = (meRes.quota && meRes.quota.lifetime_total_used) ?? 0;
  document.getElementById('myQuotaSummary').textContent = `今日累计 ${dailyUsed} 次 · 历史总计 ${lifeUsed} 次 · 仅 HTTP 200 计次`;
  renderQuotaBoxes('myQuotaGrid', meRes.quota);
  renderActivationCard();
  syncCountdownText();

  document.getElementById('oaiBaseUrl').textContent = `${STATE.baseOrigin}/v1`;
  document.getElementById('gemBaseUrl').textContent = STATE.baseOrigin;
  renderHeroEndpoint(STATE.baseOrigin);
  if (meRes.lottery) {
    renderLotteryHall(meRes.lottery);
  } else {
    renderLotteryHall(null);
  }
  switchView('portal');
  const initHash = (window.location.hash || '').replace(/^#/, '');
  switchPortalPage(VALID_PORTAL_PAGES.includes(initHash) ? initHash : 'lottery', false);
  startLotteryPoll();

  // 4) Fetch gated /api/portal/status after authentication succeeds.
  try {
    const sr = await fetch('/api/portal/status', { cache: 'no-store' });
    if (sr.status === 401) {
      const sj = await sr.json().catch(() => ({}));
      showGateView(STATE.lastGate, sj.reason || 'unauthenticated', sj.message || '登录态已失效，请重新登录。');
      return;
    }
    if (sr.ok) {
      const stRes = await sr.json().catch(() => ({}));
      renderStatus(stRes);
    }
  } catch {
    document.getElementById('portalAlert').innerHTML = '<span>暂时无法获取模型池状态，请稍后刷新。</span>';
    document.getElementById('portalAlert').classList.remove('hidden');
  }
}

function syncBanCountdown() {
  const el = document.getElementById('banCountdown');
  if (!el) return;
  const bi = STATE.banInfo || {};
  const untilStr = bi.ban_expires_at ? fmtBjtDateTime(bi.ban_expires_at) : '';
  const startEl = document.getElementById('banStartText');
  if (startEl) startEl.textContent = `封禁开始：${bi.banned_at ? `北京时间 ${fmtBjtDateTime(bi.banned_at)}` : '--'}`;
  if (STATE.banRemSec > 0) {
    el.textContent = `申诉期剩余 ${fmtDurationDHM(STATE.banRemSec)}${untilStr ? ` · 北京时间 ${untilStr} 截止` : ''}`;
  } else {
    el.textContent = untilStr ? `申诉期已截止（北京时间 ${untilStr}），等待系统处理` : '--';
  }
}

function renderBanAppealBlock() {
  const bi = STATE.banInfo || {};
  const ap = bi.active_appeal || null;
  const statusEl = document.getElementById('banAppealStatus');
  const formEl = document.getElementById('banAppealForm');
  if (ap && (!ap.status || ap.status === 'pending')) {
    const ts = ap.created_at || ap.submitted_at || ap.ts || '';
    const tsStr = ts ? fmtBjtDateTime(ts) : '';
    if (statusEl) {
      statusEl.innerHTML = `<div><span class="badge b-info">审核中</span> 申诉已提交，管理员将在封禁期内处理。</div>
        <div class="muted" style="margin-top:6px;">申诉理由：${escHtml(ap.user_reason || ap.reason || '--')}</div>
        ${tsStr ? `<div class="muted tnum" style="margin-top:4px;">提交时间：北京时间 ${escHtml(tsStr)}</div>` : ''}`;
      statusEl.classList.remove('hidden');
    }
    if (formEl) formEl.classList.add('hidden');
  } else {
    if (statusEl) { statusEl.classList.add('hidden'); statusEl.innerHTML = ''; }
    if (formEl) formEl.classList.remove('hidden');
  }
}

function renderBannedView(meRes) {
  const bi = (meRes && meRes.ban_info) || {};
  STATE.banInfo = bi;
  STATE.banRemSec = Math.max(0, Math.floor(Number(bi.remaining_seconds || 0)));
  const reasonEl = document.getElementById('banReasonText');
  if (reasonEl) reasonEl.textContent = String(bi.ban_reason || '').trim() || '管理员未填写具体原因';
  const banCount = Number(bi.ban_count || 0);
  const countEl = document.getElementById('banCountText');
  if (countEl) countEl.textContent = `累计封禁前科 ${banCount} / 3 次（满 3 次永久禁入；7 天内未申诉或驳回自动计入 +1）`;
  syncBanCountdown();
  renderBanAppealBlock();
}

async function submitBanAppeal() {
  const input = document.getElementById('banAppealInput');
  const btn = document.getElementById('banAppealSubmitBtn');
  const reason = String((input && input.value) || '').trim();
  if (reason.length < 6) {
    showToast('申诉理由请至少输入 6 个字');
    if (input) input.focus();
    return;
  }
  if (reason.length > 800) {
    showToast('申诉理由不能超过 800 字');
    if (input) input.focus();
    return;
  }
  if (btn && btn.disabled) return;
  if (btn) { btn.disabled = true; btn.textContent = '提交中…'; }
  try {
    const r = await fetch('/api/portal/appeals', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
      body: JSON.stringify({ reason }),
    });
    const j = await r.json().catch(() => ({}));
    if (r.status === 401) {
      showGateView(STATE.lastGate, j.reason || 'unauthenticated', j.message || '登录态已失效，请重新登录。');
      return;
    }
    if (!r.ok || j.ok === false) {
      showToast(j.message || '申诉提交失败，请稍后重试');
      return;
    }
    if (input) input.value = '';
    if (j && j.ban_info) {
      renderBannedView({ ban_info: (j && j.ban_info) || STATE.banInfo });
    } else if (typeof loadPortal === 'function') {
      await loadPortal();
    } else {
      renderBannedView({ ban_info: STATE.banInfo });
    }
    showToast(j.message || '申诉已提交，请耐心等待管理员审核');
  } catch {
    showToast('网络错误，请稍后重试');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '提交申诉'; }
  }
}
window.submitBanAppeal = submitBanAppeal;

setInterval(() => {
  if (STATE.resetSec > 0) STATE.resetSec -= 1;
  syncCountdownText();
  if (STATE.lottery && STATE.lottery.lottery_mode_enabled) {
    if (STATE.lottery.current_open_window && STATE.lotWindowRemSec > 0) {
      STATE.lotWindowRemSec -= 1;
      if (STATE.lotWindowRemSec === 0) refreshLotterySilent();
    } else if (!STATE.lottery.current_open_window && STATE.lottery.next_window && STATE.lotNextOpenSec > 0) {
      STATE.lotNextOpenSec -= 1;
      if (STATE.lotNextOpenSec === 0) refreshLotterySilent();
    }
    renderLotteryClockOnly();
  }
  if (STATE.banInfo && STATE.banRemSec > 0) {
    STATE.banRemSec -= 1;
    syncBanCountdown();
    if (STATE.banRemSec === 0) loadPortal();
  }
}, 1000);

loadPortal();

