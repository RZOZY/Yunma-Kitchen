async function logoutPortal() {
  if (window.ZyLayoutPrefs) window.ZyLayoutPrefs.abortPending('portal');
  resetPortalSession();
  try {
    await fetch('/auth/discord/logout', { method: 'POST', headers: { 'Accept': 'application/json' } });
  } catch {}
  showToast('已退出登录');
  await loadPortal();
}

function syncCountdownText() {
  const hc = document.getElementById('heroCountdown');
  if (hc) hc.textContent = fmtCountdown(STATE.resetSec);
}

function renderStatus(stRes) {
  if (stRes.site_title) {
    document.getElementById('siteTitle').textContent = stRes.site_title;
    const mobTitle = document.getElementById('siteTitleMob');
    if (mobTitle) mobTitle.textContent = stRes.site_title;
    document.title = stRes.site_title;
  }
  const maintClosed = Boolean(stRes.maintenance_closed);
  const maintMsg = String(stRes.maintenance_message || '').trim() || '雲猫小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！';
  STATE.maintenanceClosed = maintClosed;
  STATE.maintenanceMessage = maintMsg;
  const pMaintBox = document.getElementById('portalMaintenanceBox');
  const pMaintMsg = document.getElementById('portalMaintenanceMsg');
  if (pMaintBox) pMaintBox.classList.toggle('hidden', !maintClosed);
  if (pMaintMsg) pMaintMsg.textContent = maintMsg;
  if (STATE.lottery) { try { renderLotteryApplyBox(); } catch {} }
  renderAnnouncementCard(document.getElementById('announcementBox'), stRes.active_announcement);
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

  /* status 若携带信誉数据则同步刷新横幅；仅在已登录门户内生效 */
  if (stRes.standing_notice && typeof stRes.standing_notice === 'object') {
    try { renderStandingNotice(stRes.standing_notice); } catch {}
  } else if (STATE.lastUser && STATE.standingNotice !== undefined) {
    try { renderStandingNotice(); } catch {}
  }
}

const STANDING_FOLD_KEY = 'egg_standing_folded_uid';

function fmtStandingCountdown(sec) {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  return h > 0 ? `${h} 小时 ${m} 分` : `${m} 分`;
}

function openStandingAppeal() {
  switchPortalPage('profile');
  /* 等页面切换完成布局后再定位申诉卡片 */
  requestAnimationFrame(() => {
    const card = document.getElementById('lotAppealCard');
    if (card) card.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });
}

function toggleStandingBanner() {
  const el = document.getElementById('standingNoticeBanner');
  if (!el) return;
  const folded = !el.classList.contains('folded');
  el.classList.toggle('folded', folded);
  const uid = el.dataset.latestUid || '';
  try {
    if (folded && uid) localStorage.setItem(STANDING_FOLD_KEY, uid);
    else localStorage.removeItem(STANDING_FOLD_KEY);
  } catch {}
  const btn = document.getElementById('standingFoldBtn');
  if (btn) {
    btn.textContent = folded ? '展开' : '收起';
    btn.setAttribute('aria-expanded', folded ? 'false' : 'true');
  }
}

/* 头像仅允许站内代理路径（如 /api/portal/avatar/...），禁止外部直连 */
function portalSafeAvatar(url) {
  const u = String(url || '').trim();
  if (/\d{15,22}/.test(u)) return '';
  if ((u.startsWith('/api/portal/avatar/') || u.startsWith('/__zy/admin/avatar/')) && !u.includes('..') && !u.includes('\\')) return u;
  return '';
}

/* 无参调用时复用最近一次信誉数据，并合并最新摇号状态（冻结/层数），供轮询刷新横幅 */
function standingNoticeFromState() {
  const base = Object.assign({}, STATE.standingNotice || {});
  const my = STATE.lottery && STATE.lottery.my_status;
  if (my && typeof my === 'object') {
    if (my.standing_notice && typeof my.standing_notice === 'object') Object.assign(base, my.standing_notice);
    if (my.application_frozen != null) base.application_frozen = Boolean(my.application_frozen);
    if (my.penalty_stacks != null) base.penalty_stacks = my.penalty_stacks;
  }
  return base;
}

function renderStandingNotice(sn) {
  const el = document.getElementById('standingNoticeBanner');
  if (!el) return;
  if (sn === undefined) sn = standingNoticeFromState();
  else STATE.standingNotice = sn || null;
  sn = sn || {};
  const stacks = Number(sn.penalty_stacks || 0);
  const strikes = Number(sn.code_strike_count || 0);
  const junk = Number(sn.active_junk_strikes || 0);
  const events = Array.isArray(sn.events) ? sn.events : [];
  const show = stacks > 0 || strikes > 0 || junk > 0 || Boolean(sn.application_frozen) || events.length > 0;
  if (!show) {
    el.classList.add('hidden');
    el.classList.remove('folded', 'is-warn');
    el.innerHTML = '';
    delete el.dataset.latestUid;
    return;
  }
  const latest = events[0] || null;
  const latestUid = latest && latest.event_uid ? String(latest.event_uid) : '';
  let foldedUid = '';
  try { foldedUid = localStorage.getItem(STANDING_FOLD_KEY) || ''; } catch {}
  const folded = Boolean(latestUid) && foldedUid === latestUid;
  const warn = stacks > 0 || strikes > 0 || junk > 0 || Boolean(sn.application_frozen);

  const chips = [];
  chips.push(`<span class="p-standing-chip ${stacks > 0 ? 'is-warn' : ''} tnum">DEBUFF ${stacks}/${Number(sn.penalty_cap ?? 4)} 层</span>`);
  chips.push(`<span class="p-standing-chip ${junk > 0 ? 'is-warn' : ''} tnum">水字告警 ${junk}/${Number(sn.junk_strike_limit ?? 4)}</span>`);
  chips.push(`<span class="p-standing-chip ${strikes > 0 ? 'is-warn' : ''} tnum">防码拦截 ${strikes}/${Number(sn.code_strike_limit ?? 3)}</span>`);
  const decayAt = Number(sn.next_auto_decay_at || 0);
  if (stacks > 0 && decayAt > 0) {
    const left = decayAt - Math.floor(Date.now() / 1000);
    chips.push(`<span class="p-standing-chip tnum" title="连续 72 小时无新违规后自动减免一层">72h 自愈 ${left > 0 ? fmtStandingCountdown(left) : '即将生效'}</span>`);
  }
  if (sn.application_frozen) chips.push('<span class="p-standing-chip is-err">申请已冻结</span>');

  const evHtml = latest ? `
      <div class="p-standing-event">
        <div class="p-standing-title">${escHtml(portalScrubText(latest.title || latest.kind || '信誉变动'))}</div>
        ${latest.detail ? `<div class="p-standing-detail">${escHtml(portalScrubText(latest.detail || ''))}</div>` : ''}
        ${Number(latest.created_at) > 0 && typeof fmtLocalTime === 'function' ? `<div class="p-standing-time muted tnum">${escHtml(fmtLocalTime(latest.created_at))}</div>` : ''}
      </div>` : '';

  el.dataset.latestUid = latestUid;
  el.classList.toggle('is-warn', warn);
  el.classList.toggle('folded', folded);
  el.innerHTML = `
    <div class="p-standing-head">
      <span class="p-standing-label">信誉与风控</span>
      <div class="p-standing-chips">${chips.join('')}</div>
      <div class="p-standing-actions">
        <button class="btn btn-tonal btn-sm" type="button" onclick="openStandingAppeal()">信誉申诉</button>
        <button class="btn btn-ghost btn-sm" type="button" id="standingFoldBtn" aria-expanded="${folded ? 'false' : 'true'}" onclick="toggleStandingBanner()">${folded ? '展开' : '收起'}</button>
      </div>
    </div>
    <div class="p-standing-body">${evHtml}</div>`;
  el.classList.remove('hidden');
}

async function refreshSessionGate(reason, message) {
  const previous = STATE.lastGate;
  try {
    const response = await fetch('/api/portal/gate', { cache: 'no-store' });
    if (!response.ok) return;
    const gate = await response.json();
    // 只更新触发请求的这次门禁，避免迟到的响应覆盖新会话。
    if (gate && gate.ok !== false && STATE.view === 'gate' && STATE.lastGate === previous) {
      showGateView(gate, reason, message);
    }
  } catch {
    // 网络异常时保留首次渲染的门禁和登录失效原因。
  }
}

function showBannedSession(meRes) {
  if (window.ZyLayoutPrefs) window.ZyLayoutPrefs.abortPending('portal');
  resetPortalSession();
  clearPortalAppealDrafts();
  STATE.lastUser = meRes.user;
  if (typeof window.syncZyPanelDeck === 'function') window.syncZyPanelDeck({ surface: 'portal', closeMenus: true, clearTemp: true });
  STATE.rawKey = '';
  STATE.maskedKey = '';
  STATE.showKey = false;
  STATE.keyDestroyed = false;
  const keyDisplay = document.getElementById('myKeyDisplay');
  if (keyDisplay) keyDisplay.textContent = 'sk-••••••••';
  renderBannedView(meRes);
  switchView('banned');
}

function renderConnectInfo(meRes) {
  // Populate authenticated user, key, activation, and personal quota.
  STATE.lastUser = meRes.user;
  /* 仅正常登录会走到这里；旧节点不下发 layout_prefs 时保留本地布局 */
  if (window.ZyLayoutPrefs && meRes.layout_prefs) window.ZyLayoutPrefs.applySnapshot('portal', meRes.layout_prefs);
  STATE.lastQuota = meRes.quota || {};
  STATE.activation = meRes.activation || null;
  STATE.keyDestroyed = Boolean(meRes.key.destroyed);
  STATE.rawKey = STATE.keyDestroyed ? '' : (meRes.key.key_value || '');
  STATE.maskedKey = meRes.key.key_preview || 'sk-••••••••';
  STATE.showKey = false;
  STATE.resetSec = Number((meRes.quota && meRes.quota.seconds_until_reset) || 0);
  if (meRes.quota && (meRes.quota.reset_bjt_hm || meRes.quota.seconds_until_reset)) STATE.resetHm = getBjtResetHm(meRes.quota);

  renderKeyStateUI();
  const rawUname = meRes.user.display_name || meRes.user.global_name || meRes.user.username || '社区成员';
  const uname = /^\d{15,22}$/.test(rawUname) ? '社区成员' : (typeof portalScrubText === 'function' ? portalScrubText(rawUname) : rawUname);
  const tierName = (meRes.quota && meRes.quota.tier_name) || meRes.user.tier_name || '默认档';
  const rpm = (meRes.quota && meRes.quota.rpm_limit) ?? '--';
  const isAdmin = meRes.user.is_admin === true;
  const adminBadgeHtml = isAdmin ? '<span class="badge b-ultra admin-badge" title="免闭站与摇号直通特权">管理员直通</span>' : '';
  document.getElementById('userMeta').innerHTML = `${escHtml(`${uname} · 档位 ${tierName} · 限速 ${rpm} 次/分`)}${adminBadgeHtml ? ` ${adminBadgeHtml}` : ''}`;
  renderActivationCard();
  syncCountdownText();

  document.getElementById('oaiBaseUrl').textContent = `${STATE.baseOrigin}/v1`;
  document.getElementById('gemBaseUrl').textContent = STATE.baseOrigin;
  renderHeroEndpoint(STATE.baseOrigin);

  // 顶栏身份与个人名片随最新会话同步，切换账号后刷新接入页即时生效。
  const safeAvatar = portalSafeAvatar(meRes.user.avatar_url);
  renderProfileCard(uname, tierName, safeAvatar);

  const iniChar = escHtml(String(uname).replace(/^[@#]+/, '').trim().slice(0, 1).toUpperCase() || '社');
  const avatarEl = `<span class="user-avatar" aria-hidden="true"><span class="user-avatar-ini">${iniChar}</span>${safeAvatar ? `<img src="${escHtml(safeAvatar)}" alt="" referrerpolicy="no-referrer" onerror="this.remove()" />` : ''}</span>`;
  document.getElementById('headerActions').innerHTML = `
    <span class="user-chip" title="${escHtml(uname)}">${avatarEl}<span class="user-chip-name">${escHtml(uname)}</span></span>${adminBadgeHtml}`;
}

async function loadPortal(preferredPage) {
  const wantPage = typeof preferredPage === 'string' ? resolvePortalPage(preferredPage) : '';
  const session = STATE.sessionSeq;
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
    if (STATE.sessionSeq !== session) return;
    showGateView(STATE.lastGate, 'discord_api_error', '无法连接门户服务，请稍后刷新重试。');
    return;
  }

  // 等待期间会话已被重置（退出或失效）时，丢弃这次迟到的身份响应。
  if (STATE.sessionSeq !== session) return;

  // 2) HTTP 401 or not logged_in -> render full-screen Gate View in-place (never call /api/portal/status).
  const meReason = typeof meRes.reason === 'string' ? meRes.reason : '';
  const meMessage = typeof meRes.message === 'string' ? meRes.message.trim() : '';
  const gateReason = urlReason || meReason || 'unauthenticated';
  const gateMsg = urlError || (urlReason ? getReasonMessage(urlReason) : (meReason && meReason !== 'unauthenticated' ? meMessage : ''));
  if (meStatus === 401 || !meRes.logged_in || !meRes.user) {
    showGateView(meRes.gate, gateReason, gateMsg);
    return;
  }

  // 2b) Banned within 7-day appeal window -> dedicated banned view (no key, never call /api/portal/status).
  if (meRes.user_state === 'banned') {
    if (loginOk || urlReason || urlError) window.history.replaceState({}, '', window.location.pathname);
    showBannedSession(meRes);
    return;
  }
  STATE.banInfo = null;
  STATE.banRemSec = 0;

  // 2c) Logged in but no key issued -> gate view.
  if (!meRes.key) {
    showGateView(meRes.gate, gateReason, gateMsg);
    return;
  }

  // 3) Clean OAuth query params once inside authenticated portal, preserving any deep-link hash.
  const initPage = wantPage || resolvePortalPage(window.location.hash);
  if (loginOk || urlReason || urlError) {
    const nextHash = initPage ? '#' + initPage : (window.location.hash || '');
    window.history.replaceState({}, '', window.location.pathname + nextHash);
    if (loginOk) showToast('欢迎回来！饭票已为你刷新');
  }

  renderConnectInfo(meRes);
  renderQuotaBoxes('myQuotaGrid', meRes.quota);
  renderStandingNotice(meRes.standing_notice || (meRes.lottery && meRes.lottery.my_status && meRes.lottery.my_status.standing_notice) || null);
  renderLotterySnapshot(meRes.lottery || null);
  switchView('portal');
  switchPortalPage(initPage || 'lottery', Boolean(initPage));
  startLotteryPoll();

  // 4) Fetch gated /api/portal/status after authentication succeeds.
  const isStale = () => STATE.sessionSeq !== session || STATE.view !== 'portal';
  try {
    const sr = await fetch('/api/portal/status', { cache: 'no-store' });
    if (isStale()) return;
    if (sr.status === 401) {
      const sj = await sr.json().catch(() => ({}));
      if (isStale()) return;
      showGateView(STATE.lastGate, sj.reason || 'unauthenticated', sj.message || '登录态已失效，请重新登录。');
      return;
    }
    if (sr.ok) {
      const stRes = await sr.json().catch(() => ({}));
      if (isStale()) return;
      renderStatus(stRes);
    }
  } catch {
    if (isStale()) return;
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
  const input = document.getElementById('banAppealInput');
  if (ap && (!ap.status || ap.status === 'pending')) {
    /* 提交期间的编辑不得滞留在隐藏表单中 */
    if (input) { input.value = ''; input.disabled = true; }
    const ts = ap.created_at || ap.submitted_at || ap.ts || '';
    const tsStr = ts ? fmtBjtDateTime(ts) : '';
    if (statusEl) {
      statusEl.innerHTML = `<div><span class="badge b-info">审核中</span> 申诉已提交，管理员将在封禁期内处理。</div>
        <div class="muted" style="margin-top:6px;">申诉理由：${escHtml(portalScrubText(ap.user_reason || ap.reason || '--'))}</div>
        ${tsStr ? `<div class="muted tnum" style="margin-top:4px;">提交时间：北京时间 ${escHtml(tsStr)}</div>` : ''}`;
      statusEl.classList.remove('hidden');
    }
    if (formEl) formEl.classList.add('hidden');
  } else {
    if (statusEl) { statusEl.classList.add('hidden'); statusEl.innerHTML = ''; }
    if (formEl) formEl.classList.remove('hidden');
    if (input) input.disabled = false;
  }
}

function renderBannedView(meRes) {
  const bi = (meRes && meRes.ban_info) || {};
  STATE.banInfo = bi;
  STATE.banRemSec = Math.max(0, Math.floor(Number(bi.remaining_seconds || 0)));
  const reasonEl = document.getElementById('banReasonText');
  if (reasonEl) reasonEl.textContent = portalScrubText(String(bi.ban_reason || '').trim() || '管理员未填写具体原因');
  const banCount = Number(bi.ban_count || 0);
  const countEl = document.getElementById('banCountText');
  if (countEl) countEl.textContent = `累计封禁前科 ${banCount} / 3 次（满 3 次永久禁入；7 天内未申诉或驳回自动计入 +1）`;
  syncBanCountdown();
  renderBanAppealBlock();
}

async function submitBanAppeal() {
  const input = document.getElementById('banAppealInput');
  const btn = document.getElementById('banAppealSubmitBtn');
  /* 提交进行中不重复处理，避免校验分支提前解锁输入框 */
  if (btn && btn.disabled) return;
  const reason = String((input && input.value) || '').trim();
  /* 取值后立即清空并锁定，避免原始数字 ID 在 401 或网络错误后滞留页面 */
  STATE.appealDraft = '';
  if (input) { input.value = ''; input.disabled = true; }
  if (reason.length < 6) {
    showToast('申诉理由请至少输入 6 个字');
    if (input) { input.disabled = false; input.focus(); }
    return;
  }
  if (reason.length > 800) {
    showToast('申诉理由不能超过 800 字');
    if (input) { input.disabled = false; input.focus(); }
    return;
  }
  if (btn) { btn.disabled = true; btn.textContent = '提交中…'; }
  try {
    const r = await fetch('/api/portal/appeals', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
      body: JSON.stringify({ reason }),
    });
    const j = await r.json().catch(() => ({}));
    if (r.status === 401) {
      clearPortalAppealDrafts();
      showGateView(STATE.lastGate, j.reason || 'unauthenticated', j.message || '登录态已失效，请重新登录。');
      return;
    }
    if (!r.ok || j.ok === false) {
      clearPortalAppealDrafts();
      if (input) input.disabled = false;
      showToast(j.message || '申诉提交失败，请稍后重试');
      return;
    }
    if (j && j.ban_info) {
      renderBannedView({ ban_info: (j && j.ban_info) || STATE.banInfo });
    } else if (typeof loadPortal === 'function') {
      await loadPortal();
    } else {
      renderBannedView({ ban_info: STATE.banInfo });
    }
    showToast(j.message || '申诉已提交，请耐心等待管理员审核');
  } catch {
    clearPortalAppealDrafts();
    if (input) input.disabled = false;
    showToast('网络错误，请稍后重试');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '提交申诉'; }
  }
}
window.submitBanAppeal = submitBanAppeal;

setInterval(() => {
  if (STATE.resetSec > 0) STATE.resetSec -= 1;
  syncCountdownText();
  if (STATE.view === 'portal' && STATE.lottery && STATE.lottery.lottery_mode_enabled) {
    if (STATE.lottery.current_open_window && STATE.lotWindowRemSec > 0) {
      STATE.lotWindowRemSec -= 1;
      if (STATE.lotWindowRemSec === 0) refreshLotterySilent();
    } else if (!STATE.lottery.current_open_window && STATE.lottery.next_window && STATE.lotNextOpenSec > 0) {
      STATE.lotNextOpenSec -= 1;
      if (STATE.lotNextOpenSec === 0) refreshLotterySilent();
    }
    renderLotteryClockOnly();
    syncTicketExpiryClock();
  }
  if (STATE.view === 'banned' && STATE.banInfo && STATE.banRemSec > 0) {
    STATE.banRemSec -= 1;
    syncBanCountdown();
    if (STATE.banRemSec === 0) loadPortal();
  }
}, 1000);

loadPortal();
