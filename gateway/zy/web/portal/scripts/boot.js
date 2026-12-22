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
  if (meStatus === 401 || !meRes.logged_in || !meRes.user || !meRes.key) {
    const reason = urlReason || meRes.reason || 'unauthenticated';
    const msg = urlError || (urlReason ? REASON_MESSAGES[urlReason] : (meRes.reason && meRes.reason !== 'unauthenticated' ? meRes.message : ''));
    showGateView(meRes.gate, reason, msg);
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
  document.getElementById('userMeta').textContent = `${uname} · 档位 ${tierName} · 限速 ${rpm} 次/分`;
  renderProfileCard(uname, tierName, meRes.user.avatar_url);

  const avatarEl = meRes.user.avatar_url
    ? `<img class="user-avatar" src="${escHtml(meRes.user.avatar_url)}" alt="" />`
    : `<span class="user-avatar">${escHtml(String(uname).slice(0, 1).toUpperCase())}</span>`;
  document.getElementById('headerActions').innerHTML = `
    <span class="user-chip" title="${escHtml(uname)}">${avatarEl}<span class="user-chip-name">${escHtml(uname)}</span></span>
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
  if (STATE.activation && STATE.activation.required && STATE.activation.active && STATE.activation.remaining_seconds > 0) {
    STATE.activation.remaining_seconds -= 1;
    if (STATE.activation.remaining_seconds === 0) {
      STATE.activation.active = false;
      renderActivationCard();
    } else if (STATE.activation.remaining_seconds % 30 === 0) {
      renderActivationCard();
    }
  }
}, 1000);

loadPortal();

