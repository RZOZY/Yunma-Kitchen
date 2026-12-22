const VALID_PORTAL_PAGES = ['lottery', 'arena', 'ticket', 'connect', 'profile', 'records', 'lotlog', 'reputation'];
const PORTAL_PROFILE_ALIASES = { records: 'calls', lotlog: 'lotlog', reputation: 'reputation' };
const PROFILE_VIEW_HASH = { calls: 'records', lotlog: 'lotlog', reputation: 'reputation' };
if (typeof window.enterArenaPage !== 'function') window.enterArenaPage = function () {};
if (typeof window.leaveArenaPage !== 'function') window.leaveArenaPage = function () {};
function switchPortalPage(page, updateHash = true) {
  const requested = VALID_PORTAL_PAGES.includes(page) ? page : 'lottery';
  const sub = PORTAL_PROFILE_ALIASES[requested] || null;
  const target = sub ? 'profile' : requested;
  const prev = STATE.activePage;
  if (prev === 'arena' && target !== 'arena') { try { window.leaveArenaPage && window.leaveArenaPage(); } catch (e) {} }
  STATE.activePage = target;
  document.querySelectorAll('.p-page').forEach(el => el.classList.toggle('active', el.id === 'p-page-' + target));
  document.querySelectorAll('.p-nav-btn[data-ppage]').forEach(btn => btn.classList.toggle('active', btn.dataset.ppage === target));
  if (target === 'profile') {
    setProfileView(sub || STATE.profileView || 'calls', updateHash);
  } else if (updateHash && window.location.hash !== '#' + target) {
    try { window.history.replaceState({}, '', '#' + target); } catch {}
  }
  if (target === 'arena') { try { window.enterArenaPage && window.enterArenaPage(); } catch (e) {} }
}
function setProfileView(view, updateHash = true) {
  const v = ['calls', 'lotlog', 'reputation'].includes(view) ? view : 'calls';
  STATE.profileView = v;
  [['profSegRecords', 'calls'], ['profSegLotlog', 'lotlog'], ['profSegRep', 'reputation']].forEach(([id, key]) => {
    const b = document.getElementById(id);
    if (!b) return;
    b.classList.toggle('active', key === v);
    b.setAttribute('aria-selected', key === v ? 'true' : 'false');
  });
  const recEl = document.getElementById('p-page-records');
  const repEl = document.getElementById('p-page-reputation');
  if (recEl) recEl.classList.toggle('hidden', v === 'reputation');
  if (repEl) repEl.classList.toggle('hidden', v !== 'reputation');
  if (v === 'calls') switchRecTab('calls');
  else if (v === 'lotlog') switchRecTab('lottery');
  else if (typeof refreshLotterySilent === 'function') refreshLotterySilent();
  const hash = PROFILE_VIEW_HASH[v];
  if (updateHash && STATE.activePage === 'profile' && window.location.hash !== '#' + hash) {
    try { window.history.replaceState({}, '', '#' + hash); } catch {}
  }
}
function renderProfileCard(uname, tierName, avatarUrl) {
  const nameEl = document.getElementById('profName');
  if (nameEl) nameEl.textContent = uname || '社区成员';
  const tierEl = document.getElementById('profTierBadge');
  if (tierEl) tierEl.textContent = tierName || '默认档';
  const av = document.getElementById('profAvatar');
  if (av) {
    av.innerHTML = avatarUrl
      ? `<img src="${escHtml(avatarUrl)}" alt="" />`
      : escHtml(String(uname || '?').slice(0, 1).toUpperCase());
  }
  renderProfileRep();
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
    el.textContent = `${rep} · ${pity}${my.application_frozen ? ' · 申领已冻结' : ''}`;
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
  const h = (window.location.hash || '').replace(/^#/, '');
  if (VALID_PORTAL_PAGES.includes(h)) switchPortalPage(h, false);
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
}
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') closeApplyModal();
});
function syncNavBadges() {
  try { renderProfileRep(); } catch (e) {}
  const tEl = document.getElementById('navBadgeTicket');
  const rEl = document.getElementById('navBadgeRep');
  const my = (STATE.lottery && STATE.lottery.my_status) || {};
  const actExpired = Boolean(STATE.activation && STATE.activation.required && !STATE.activation.active);
  const hasGrant = Boolean(my.active_grant);
  if (tEl) {
    if (actExpired) tEl.innerHTML = '<span class="p-nav-dot err" title="饭票待续期"></span>';
    else if (hasGrant) tEl.innerHTML = '<span class="p-nav-dot ok" title="碗里有有效饭票"></span>';
    else tEl.innerHTML = '';
  }
  const stacks = Number(my.penalty_stacks || 0);
  const frozen = Boolean(my.application_frozen);
  const pendingApp = (my.appeals || []).some(a => a.status === 'pending');
  if (rEl) {
    if (frozen) rEl.innerHTML = `<span class="badge b-err tnum" style="padding:1px 6px;font-size:0.68rem;">冻结</span>`;
    else if (stacks > 0) rEl.innerHTML = `<span class="badge b-warn tnum" style="padding:1px 6px;font-size:0.68rem;">${stacks}层</span>`;
    else if (pendingApp) rEl.innerHTML = `<span class="badge b-info" style="padding:1px 6px;font-size:0.68rem;">审中</span>`;
    else rEl.innerHTML = '';
  }
}

async function activateMealTicket() {
  const btn = document.getElementById('activateBtn');
  if (btn.disabled) return;
  const prevText = btn.textContent;
  btn.disabled = true;
  btn.textContent = '核验身份中…';
  try {
    const r = await fetch('/api/portal/activate', { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (r.status === 401 || r.status === 403) {
      showGateView(STATE.lastGate, j.reason || j.error || 'guild_revoked', j.message || '身份复核未通过，请重新使用 Discord 登录。');
      return;
    }
    if (!r.ok || !j.ok) {
      showToast(j.message || '续期失败，请稍后重试');
      return;
    }
    STATE.activation = j.activation || STATE.activation;
    renderActivationCard();
    if (j.tier_name && STATE.lastUser) {
      STATE.lastUser.tier_name = j.tier_name;
      const uname = STATE.lastUser.global_name || STATE.lastUser.username;
      const rpm = STATE.lastQuota ? STATE.lastQuota.rpm_limit : '--';
      document.getElementById('userMeta').textContent = `${uname} · 档位 ${j.tier_name} · 限速 ${rpm} 次/分`;
    }
    showToast(j.message || '饭票续期成功！');
  } catch {
    showToast('网络错误，请稍后重试');
  } finally {
    btn.disabled = false;
    if (STATE.activation) renderActivationCard();
    else btn.textContent = prevText;
  }
}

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

async function rotateKey() {
  if (!confirm('确认重置你的专属 Key？旧 Key 会立即失效，今日已用次数不变。')) return;
  try {
    const r = await fetch('/api/portal/rotate-key', { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (r.status === 401 || r.status === 403) {
      showGateView(STATE.lastGate, j.reason || j.error || 'guild_revoked', j.message || '登录态已失效，请重新登录。');
      return;
    }
    if (!r.ok || !j.ok) return showToast(j.message || '重置失败');
    STATE.rawKey = j.key.key_value;
    STATE.maskedKey = j.key.key_preview;
    STATE.showKey = true;
    document.getElementById('myKeyDisplay').textContent = STATE.rawKey;
    showToast('已生成新 Key，请同步更新酒馆配置');
  } catch {
    showToast('网络错误，请重试');
  }
}

