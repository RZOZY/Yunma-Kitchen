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
  const isAdmin = Boolean(STATE.lastUser && STATE.lastUser.is_admin === true);
  const anchor = tierEl || nameEl;
  let adminEl = document.getElementById('profAdminBadge');
  if (isAdmin && anchor) {
    if (!adminEl) {
      adminEl = document.createElement('span');
      adminEl.id = 'profAdminBadge';
      adminEl.className = 'badge b-ultra admin-badge';
      adminEl.title = '免闭站与摇号直通特权';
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
    av.innerHTML = `<span class="prof-avatar-ini">${iniChar}</span>` + (avatarUrl ? `<img src="${escHtml(avatarUrl)}" alt="" referrerpolicy="no-referrer" onerror="this.remove()" />` : '');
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
  const hasGrant = Boolean(my.active_grant);
  if (tEl) {
    if (hasGrant) tEl.innerHTML = '<span class="p-nav-dot ok" title="碗里有有效饭票"></span>';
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
  try {
    const r = await fetch(path, { method: 'POST', headers: { 'Accept': 'application/json' } });
    const j = await r.json().catch(() => ({}));
    if (r.status === 401) {
      showGateView(STATE.lastGate, j.reason || 'unauthenticated', j.message || '登录态已失效，请重新登录。');
      return null;
    }
    if (r.status === 403 && j.error === 'account_banned') {
      await loadPortal();
      return null;
    }
    if (!r.ok || !j.ok || !j.key) {
      showToast(j.message || j.detail || failMsg);
      return null;
    }
    return j;
  } catch {
    showToast('网络错误，请重试');
    return null;
  } finally {
    KEY_OP_BUSY = false;
  }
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
  renderKeyStateUI();
  showToast('已生成新 Key，请同步更新酒馆配置');
}
window.destroyKey = destroyKey;
window.regenerateKey = regenerateKey;
window.rotateKey = regenerateKey;

