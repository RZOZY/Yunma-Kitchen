const VALID_PORTAL_PAGES = ['lottery', 'arena', 'ticket', 'records', 'profile'];
/* 旧版深链别名，统一归一到现行页面 */
const PORTAL_PAGE_ALIASES = { connect: 'ticket', lotlog: 'ticket', credentials: 'ticket', calls: 'records', reputation: 'profile' };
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
function switchPortalPage(page, updateHash = true) {
  const target = resolvePortalPage(page) || 'lottery';
  const prev = STATE.activePage;
  if (prev === 'arena' && target !== 'arena') { try { window.leaveArenaPage && window.leaveArenaPage(); } catch (e) {} }
  STATE.activePage = target;
  document.querySelectorAll('.p-page').forEach(el => el.classList.toggle('active', el.id === 'p-page-' + target));
  if (window.PORTAL_TREE_CTRL && typeof window.PORTAL_TREE_CTRL.syncActive === 'function') window.PORTAL_TREE_CTRL.syncActive();
  if (typeof window.syncZyPanelDeck === 'function') window.syncZyPanelDeck({ surface: 'portal', closeMenus: true, clearTemp: Boolean(prev && prev !== target) });
  pullPortalLayout();
  if (updateHash && window.location.hash !== '#' + target) {
    try { window.history.replaceState({}, '', '#' + target); } catch {}
  }
  if (target === 'arena') {
    try { window.enterArenaPage && window.enterArenaPage(); } catch (e) {}
  } else if (target === 'ticket' || target === 'records') {
    /* 沿用当前筛选条件；凭证页每次进入都更新摇号流水，调用页仅首次加载 */
    const needLoad = !REC.loaded || (target === 'ticket' && prev !== 'ticket');
    if (needLoad && !REC.loading) loadRecords();
  } else if (target === 'profile') {
    renderProfileRep();
    refreshLotterySilent();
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
    if (profile === 'err') { tone = 'err'; title = '申领已冻结'; }
    else if (profile === 'warn') { tone = 'warn'; title = '当前 ' + stacks + ' 层违约'; }
    else if (profile === 'info') { tone = 'info'; title = '申诉审核中'; }
    else if (hasGrant) { tone = 'ok'; title = '碗里有有效饭票'; }
    dot.className = 'peer-dot p-base-dot ' + tone;
    dot.title = title;
  }
  if (window.PORTAL_TREE_CTRL) window.PORTAL_TREE_CTRL.render();
}

/* ---------- 全视口树菜单（用户终端） ---------- */
const PORTAL_TREE_SCHEMA = [
  {
    id: 'term-user', label: '用户', kind: 'terminal',
    icon: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    children: [
      {
        id: 'grp-hall', label: '大厅', icon: '<path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V21h14V9.5"/><path d="M10 21v-6h4v6"/>',
        children: [
          { id: 'leaf-lottery', label: '休栖', tab: 'lottery', icon: '<path d="M4 11h16v3a6 6 0 0 1-6 6h-4a6 6 0 0 1-6-6z"/><path d="M2 11h20M9 7c0-1 1-1 1-2M14 7c0-1 1-1 1-2"/>' },
          { id: 'leaf-arena', label: '博弈', tab: 'arena', icon: '<path d="M3 12h4l3-7 4 14 3-7h4"/>' },
        ],
      },
      {
        id: 'grp-center', label: '中心', icon: '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="11" r="2"/><path d="M6 16a3 3 0 0 1 6 0M15 10h3M15 14h3"/>',
        // 『中心』全局唯一，仅挂载在已解锁的最高权限终端下
        enabled: window.resolveZyCenterOwner(['user']) === 'user',
        children: [
          { id: 'leaf-ticket', label: '凭证', tab: 'ticket', icon: '<path d="M3 8a2 2 0 0 0 2-2h14a2 2 0 0 0 2 2v2a2 2 0 0 0 0 4v2a2 2 0 0 0-2 2H5a2 2 0 0 0-2-2v-2a2 2 0 0 0 0-4z"/><path d="M13 6v12"/>' },
          { id: 'leaf-records', label: '调用', tab: 'records', icon: '<path d="M9 6h12M9 12h12M9 18h12M4 6h.01M4 12h.01M4 18h.01"/>' },
          { id: 'leaf-profile', label: '个人', tab: 'profile', icon: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="10" r="3"/><path d="M6.5 19a6 6 0 0 1 11 0"/>' },
        ],
      },
    ],
  },
];
window.PORTAL_TREE_CTRL = window.createZyTreeMenu({
  menu: 'portalTreeMenu',
  stack: 'portalTreeStack',
  base: 'portalTreeBaseBtn',
  surface: 'portal',
  surfaceBreakpoint: 859,
  /* 钉住偏好按成员隔离；subjectKey 已自带 user: 前缀，匿名或非门户视图一律返回空串 */
  pinScope: () => {
    if (STATE.view !== 'portal' || !STATE.lastUser || STATE.lastUser.is_banned) return '';
    const k = window.ZyLayoutPrefs && typeof window.ZyLayoutPrefs.subjectKey === 'function' ? window.ZyLayoutPrefs.subjectKey('portal') : '';
    return k && k !== 'user:anon' ? k : '';
  },
  nodes: PORTAL_TREE_SCHEMA,
  getActiveTab: () => STATE.activePage || 'lottery',
  onSelect: node => {
    switchPortalPage(node.tab);
    window.scrollTo(0, 0);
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
    const repText = profile === 'err' ? '申领已冻结' : (profile === 'warn' ? '当前 ' + stacks + ' 层违约' : (profile === 'info' ? '申诉审核中' : ''));
    if (node.tab === 'ticket') return hasGrant ? '凭证（碗里有有效饭票）' : '凭证';
    if (node.tab === 'profile') return profile === 'err' ? '个人（申领已冻结）' : (profile === 'warn' ? '个人（当前 ' + stacks + ' 层违约）' : (profile === 'info' ? '个人（申诉审核中）' : '个人'));
    if (node.id === 'grp-center') {
      const detail = repText || (hasGrant ? '碗里有有效饭票' : '');
      return detail ? '中心（' + detail + '）' : '中心';
    }
    return node.label;
  },
});
window.resetPortalTreeMenu = function () {
  /* 必须最先清空身份：reset 期间 pinScope 才会返回空串，上一位成员的钉住与固定偏好不会带入下个会话 */
  STATE.lastUser = null;
  const dot = document.getElementById('portalTreeDot');
  if (dot) {
    dot.className = 'peer-dot p-base-dot hidden';
    dot.title = '';
  }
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
    if (!isStale()) showToast('网络错误，请重试');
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
