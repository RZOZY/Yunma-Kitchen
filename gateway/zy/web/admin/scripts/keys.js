/* ==================== 2. 用户管理 ==================== */
/* ---------- 三态成员列表 + 主身份组筛选 + 底部均匀操作面板 ---------- */
/* 选中瞬间记下的不可变删档标识：ref -> duPurgeTargetOf(ref)。只存内存，不进 DOM */
const duSelectedPurgeIds = new Map();
/* 选中集合自行维护上表，任何入口（含其他脚本直接 clear）都不会漏记；重复选中保留首次记录 */
const duSelectedIds = new (class extends Set {
  add(ref) {
    if (!this.has(ref)) duSelectedPurgeIds.set(ref, duPurgeTargetOf(ref));
    return super.add(ref);
  }
  delete(ref) {
    duSelectedPurgeIds.delete(ref);
    return super.delete(ref);
  }
  clear() {
    duSelectedPurgeIds.clear();
    super.clear();
  }
})();
let DU_USERS = new Map();
let DU_BUSY = false;
let DU_LAST = null;
const DU_STATE = { state: 'all', role: '', q: '', ticket_filter: 'all', debuff_filter: 'all', page: 1 };
/* 主身份组下拉只向 DOM 写入不透明选项键，真实 role_id 仅存内存；映射只增不删，重绘后旧键仍指向同一身份组 */
const DU_ROLE_OPT_TO_ID = new Map();
const DU_ROLE_ID_TO_OPT = new Map();
/* 空值与不含数字的哨兵值（如 __none__）原样保留 */
function duRoleOptKey(roleId) {
  const id = String(roleId ?? '');
  if (!/\d/.test(id)) return id;
  let key = DU_ROLE_ID_TO_OPT.get(id);
  if (!key) {
    key = 'role_' + (DU_ROLE_ID_TO_OPT.size + 1);
    DU_ROLE_ID_TO_OPT.set(id, key);
    DU_ROLE_OPT_TO_ID.set(key, id);
  }
  return key;
}
/* 未登记的键返回空串，由加载流程回落到默认身份组 */
function duRoleIdOf(optKey) {
  const key = String(optKey ?? '').trim();
  return DU_ROLE_OPT_TO_ID.get(key) ?? (/\d/.test(key) ? '' : key);
}
const DU_PAGE_SIZE = 100;
const DU_PAGE = { page: 1, pages: 1, total: 0 };
let _duLoadSeq = 0;
let _duSearchTimer = null;
const DU_STATES = [['all', '全部'], ['normal', '正常'], ['risk', '风险'], ['banned', '封禁'], ['expired', '到期归档']];
const DU_ACTION_LABELS = {
  reverify: '复核', clear_risk: '清风险', clear_penalties: '清DEBUFF', reset_key: '重置Key',
  ban: '封禁', unban: '解封', kick_delete: '踢出重登', add_debuff: '加 1 层 DEBUFF',
  purge_member: '彻底删除档案与布局',
};
const DU_DEFAULT_BUCKETS = ['pg-gemini-4-carbon', 'pg-gemini-4-neon', 'pg-gemini-helium'];

/* ---------- 北京时间工具（全局复用） ---------- */
function fmtBjtDate(d) {
  try {
    let date = d instanceof Date ? d : (d ? new Date(Number(d) > 1e12 ? Number(d) : Number(d) * 1000) : new Date());
    if (isNaN(date.getTime())) date = new Date();
    return new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(date);
  } catch { return ''; }
}
function bjtClockParts(date) {
  const out = {};
  try {
    new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
      .formatToParts(date).forEach(p => { out[p.type] = p.value; });
  } catch {}
  if (out.hour === '24') out.hour = '00';
  return out;
}
function fmtBjtTs(ts) {
  const n = Number(ts || 0);
  if (!n) return '--';
  try { return new Date((n > 1e12 ? n : n * 1000)).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }); } catch { return '--'; }
}
function duEsc(s) { return escAttr(s).replace(/'/g, '&#39;'); }
function duNum(v) { const n = Number(v); return Number.isFinite(n) ? n : 0; }
function duEpoch(v) { const n = duNum(v); return n > 1e12 ? n / 1000 : n; }

/* ---------- 行渲染 ---------- */
function duStateOf(u) {
  const s = String(u.state || u.user_state || '').toLowerCase();
  if (s === 'normal' || s === 'risk' || s === 'banned' || s === 'expired') return s;
  if (u.is_banned) return 'banned';
  if (duNum(u.code_strike_count) > 0 || duNum(u.penalty_stacks) > 0 || u.last_risk_reason) return 'risk';
  return 'normal';
}
function duName(u) {
  if (!u) return '成员';
  const nm = (typeof admDisplayName === 'function') ? admDisplayName(u) : String(u.display_name || u.global_name || u.username || '成员');
  if (/^\d{15,22}$/.test(nm)) return '成员';
  return (typeof admScrubText === 'function') ? admScrubText(nm) : nm;
}
/* 行引用：不透明 member_ref / purge_ref 优先，其次 @username；皆无或同页重名时分配带前缀的临时唯一标识。
   临时标识按对象缓存，保证同一对象多次调用结果一致（Map 键与 DOM data-ref 对齐），
   且绝不使用纯数字 discord_id，避免原始 ID 进入 DOM 属性。 */
const DU_ANON_REFS = new WeakMap();
let DU_ANON_SEQ = 0;
function duRef(u) {
  if (!u) return '';
  const held = DU_ANON_REFS.get(u);
  if (held) return held;
  const opaque = [u.member_ref, u.purge_ref].map(admClean).find(v => /^m_[0-9a-f]{12}$/.test(v));
  if (opaque) return opaque;
  const code = admClean(u.member_ref);
  if (code && !admHasInlineRawId(code)) return code;
  const uname = admClean(u.username).replace(/^@/, '');
  if (uname && !ADM_RAW_ID_RE.test(uname) && !admHasInlineRawId(uname)) return '@' + uname;
  return duMintRef(u);
}
function duMintRef(u) {
  const ref = '_anon_' + (++DU_ANON_SEQ).toString(36) + Math.random().toString(36).slice(2, 8);
  if (typeof u === 'object') DU_ANON_REFS.set(u, ref);
  return ref;
}
/* 建立本页成员表；引用重复时为后来者另发临时标识，避免两名成员合并为同一行 */
function duIndexUsers(list) {
  const users = new Map();
  list.forEach(u => {
    const ref = duRef(u);
    users.set(users.has(ref) ? duMintRef(u) : ref, u);
  });
  return users;
}
/* 选中时记录的删档标识；与当前成员不一致（如用户名已易主）或缺失时返回空串 */
function duHeldPurgeTarget(ref) {
  const held = duSelectedPurgeIds.get(ref);
  return held && held === duPurgeTargetOf(ref) ? held : '';
}
/* 选中引用 -> 后端所需 discord_id（仅从内存数据取，不经 DOM） */
function duTargetOf(ref) {
  const u = DU_USERS.get(ref);
  if (!u) return '';
  const code = admClean(u.member_ref) || (admClean(u.username) ? '@' + admClean(u.username).replace(/^@/, '') : '');
  return code || (u.discord_id ? String(u.discord_id) : '');
}
function duTargetsOf(refs) {
  return (Array.isArray(refs) ? refs : []).map(duTargetOf).filter(Boolean);
}
/* 彻底删档不可撤销，只提交不会随改名变化的稳定标识，绝不回退到 @username。
   仅接受字符串：数字类型的长 ID 已丢失精度，可能指向他人 */
function duPurgeTargetOf(ref) {
  const u = DU_USERS.get(ref);
  if (!u) return '';
  const pick = (v, ...rules) => {
    const text = typeof v === 'string' ? v.trim() : '';
    return rules.some(re => re.test(text)) ? text : '';
  };
  const token = /^m_[0-9a-f]{12}$/, rawId = /^[0-9]{15,22}$/;
  return pick(u.purge_ref, token, rawId) || pick(u.member_ref, token) || pick(u.discord_id, rawId);
}
function duAvatarHtml(u, cls) {
  if (typeof admAvatarHtml === 'function') return admAvatarHtml(u, duName(u), cls);
  const name = duName(u);
  const raw = String(u && u.avatar_url || '').trim();
  const url = ((raw.startsWith('/__zy/admin/avatar/') || raw.startsWith('/api/portal/avatar/')) && !raw.includes('..') && !raw.includes('\\')) ? raw : '';
  const ini = (Array.from(String(name).replace(/^[@#]+/, '').trim())[0] || '未').toUpperCase();
  const fb = `<span class="du-avatar-ini">${duEsc(ini)}</span>`;
  const img = url ? `<img src="${duEsc(url)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer" data-zy-avatar-img="1" />` : '';
  return `<span class="du-avatar${cls ? ' ' + cls : ''}" aria-hidden="true">${fb}${img}</span>`;
}
function duMemberCell(u) {
  const nm = (typeof admDisplayName === 'function') ? admDisplayName(u) : duName(u);
  const main = /^\d{15,22}$/.test(nm) ? '未命名成员' : (typeof admScrubText === 'function' ? admScrubText(nm) : nm);
  const sub = (typeof admSubLabel === 'function') ? admSubLabel(u) : '';
  return `<div class="du-member">${duAvatarHtml(u)}<span class="du-member-name" title="${duEsc(main)}">${duEsc(main)}</span>` +
    (sub ? `<span class="du-member-sub mono muted" title="${duEsc(sub)}">${duEsc(sub)}</span>` : '') + '</div>';
}
function duBanLeft(u) {
  const end = duEpoch(u.ban_expires_at);
  if (!end) return '永久';
  const left = end - Date.now() / 1000;
  if (left <= 0) return '即将到期';
  const d = Math.floor(left / 86400), h = Math.floor((left % 86400) / 3600);
  return d > 0 ? `剩余 ${d} 天 ${h} 时` : `剩余 ${h} 时 ${Math.floor((left % 3600) / 60)} 分`;
}
function duDetailCell(u, st) {
  if (st === 'banned') {
    return `<div class="du-detail">
      <span class="badge b-err">封禁</span>
      <span class="du-detail-main">${duEsc(admScrubText(u.ban_reason || '未填理由'))}</span>
      <span class="du-detail-sub tnum">${duEsc(duBanLeft(u))} · 前科 ${duNum(u.ban_count)}/3</span>
    </div>`;
  }
  if (st === 'risk') {
    return `<div class="du-detail">
      <span class="badge b-warn">风险</span>
      <span class="du-detail-main">${duEsc(admScrubText(u.last_risk_reason || '无最近原因'))}</span>
      <span class="du-detail-sub tnum">防码区 ${duNum(u.code_strike_count)}/3 · DEBUFF ${duNum(u.penalty_stacks)} 层</span>
    </div>`;
  }
  const until = u.activated_until ? fmtBjtTs(u.activated_until) : '未激活';
  if (st === 'expired') {
    return `<div class="du-detail">
      <span class="badge b-dim">到期归档</span>
      <span class="du-detail-main tnum">租约已于 ${duEsc(until)} 结束</span>
      <span class="du-detail-sub mono">${duEsc(u.key_preview || '--')}</span>
    </div>`;
  }
  return `<div class="du-detail">
    <span class="badge b-ok">正常</span>
    <span class="du-detail-main tnum">租约至 ${duEsc(until)}</span>
    <span class="du-detail-sub mono">${duEsc(u.key_preview || '--')}</span>
  </div>`;
}
function duTodayUsed(u) {
  const t = u.today_used;
  if (t && typeof t === 'object') return duNum(t.__total__ != null ? t.__total__ : Object.values(t).reduce((a, b) => a + duNum(b), 0));
  return duNum(t);
}
function duGrantCell(u) {
  const g = u.active_grant;
  const used = duTodayUsed(u);
  const grantHtml = g && typeof g === 'object'
    ? `<span class="du-grant-bucket mono" title="${duEsc(g.bucket_id || '')}">${duEsc(g.bucket_id || '--')}</span><span class="du-detail-sub tnum">余 ${duNum(g.remaining)} / ${duNum(g.granted_quota)}</span>`
    : '<span class="muted">无当锅额度</span>';
  return `<div class="du-detail">${grantHtml}<span class="du-detail-sub tnum">今日已用 ${used}</span></div>`;
}

/* ---------- 选择与操作面板 ---------- */
function syncDuSelectionUi() {
  const n = duSelectedIds.size;
  document.querySelectorAll('#dcUsersTable tr.du-row').forEach(tr => {
    const on = duSelectedIds.has(tr.dataset.ref);
    tr.classList.toggle('selected', on);
    tr.setAttribute('aria-selected', on ? 'true' : 'false');
    const cb = tr.querySelector('.du-row-cb');
    if (cb) cb.checked = on;
  });
  const all = document.getElementById('duSelectAll');
  if (all) {
    const total = DU_USERS.size;
    all.checked = total > 0 && n === total;
    all.indeterminate = n > 0 && n < total;
  }
  const txt = document.getElementById('duSelText');
  if (txt) {
    txt.classList.toggle('hidden', !n);
    if (n === 1) {
      const u = DU_USERS.get([...duSelectedIds][0]) || {};
      txt.innerHTML = `已选 <b>${duEsc(duName(u))}</b>`;
    } else if (n > 1) txt.textContent = `已选 ${n} 人`;
    else txt.textContent = '';
  }
  const clr = document.getElementById('duClearBtn');
  if (clr) clr.classList.toggle('hidden', !n);
  const bar = document.getElementById('duActionBar');
  if (bar) bar.classList.toggle('active', n > 0);
  document.querySelectorAll('#duActionBar [data-du-act]').forEach(el => {
    const singleOnly = el.hasAttribute('data-du-single');
    el.disabled = DU_BUSY || !n || (singleOnly && n !== 1);
  });
  syncDuActionsByState();
  if (DU_BUSY || !n) toggleDuManageMenu(null, false);
}
/* 按分段状态裁剪操作按钮：key -> 在哪些状态下隐藏 */
const DU_ACTION_HIDE = {
  normal: ['unban', 'clear_risk'],
  risk: ['unban'],
  banned: ['grant', 'grant_batch', 'ban'],
  all: [],
};
function syncDuActionsByState() {
  const st = DU_STATE.state;
  const hide = DU_ACTION_HIDE[st] || [];
  document.querySelectorAll('#duActionBar [data-du-key]').forEach(el => {
    el.classList.toggle('hidden', hide.includes(el.getAttribute('data-du-key')));
  });
  const unban = document.querySelector('#duActionBar [data-du-key="unban"]');
  if (unban) {
    const hi = st === 'banned';
    unban.classList.toggle('btn-primary', hi);
    unban.classList.toggle('btn-ghost', !hi);
  }
  const wrap = document.getElementById('duManageWrap');
  if (wrap) {
    const anyItem = [...wrap.querySelectorAll('.du-manage-item')].some(b => !b.classList.contains('hidden'));
    wrap.classList.toggle('hidden', !anyItem);
  }
}
function toggleDuManageMenu(ev, force) {
  if (ev && ev.stopPropagation) ev.stopPropagation();
  const menu = document.getElementById('duManageMenu');
  const btn = document.getElementById('duManageBtn');
  if (!menu || !btn) return;
  let open = typeof force === 'boolean' ? force : menu.classList.contains('hidden');
  if (open && btn.disabled) open = false;
  menu.classList.toggle('hidden', !open);
  btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  btn.classList.toggle('active', open);
  if (open) {
    const first = menu.querySelector('.du-manage-item:not(.hidden):not([disabled])');
    if (first && ev && ev.detail === 0) first.focus();
  }
}
function duManagePick(action) {
  toggleDuManageMenu(null, false);
  duBatch(action);
}
/* 用户管理页静态控件的事件委托：只认显式白名单动作，批量操作键取自按钮的 data-du-key。
   purge_member、分段、分页与表格行由各自的容器监听负责，均不带 data-du-action，避免重复触发 */
document.addEventListener('click', e => {
  const btn = e.target && e.target.closest ? e.target.closest('[data-du-action]') : null;
  if (!btn || btn.disabled) return;
  switch (btn.dataset.duAction) {
    case 'roles-open': openPrimaryRolesModal(); break;
    case 'pre-blacklist-open': openPreBlacklistView(); break;
    case 'clear-selection': duClearSelection(); break;
    case 'batch': duBatch(btn.dataset.duKey); break;
    case 'grant': duGrantDirect(); break;
    case 'grant-batch': duBatchGrantDirect(); break;
    case 'manage-toggle': toggleDuManageMenu(e); break;
    case 'manage-pick': duManagePick(btn.dataset.duKey); break;
  }
});
document.addEventListener('change', e => {
  const el = e.target && e.target.closest ? e.target.closest('[data-du-change]') : null;
  if (!el) return;
  switch (el.dataset.duChange) {
    case 'role': onDuRoleChange(el.value); break;
    case 'ticket-filter': onDuFilterChange('ticket_filter', el.value); break;
    case 'debuff-filter': onDuFilterChange('debuff_filter', el.value); break;
  }
});
document.addEventListener('input', e => {
  const el = e.target && e.target.closest ? e.target.closest('[data-du-input]') : null;
  if (!el) return;
  switch (el.dataset.duInput) {
    case 'search': onDuSearchInput(el.value); break;
  }
});
document.addEventListener('click', e => {
  const wrap = document.getElementById('duManageWrap');
  if (wrap && e.target && !wrap.contains(e.target)) toggleDuManageMenu(null, false);
});
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape') return;
  const menu = document.getElementById('duManageMenu');
  if (!menu || menu.classList.contains('hidden')) return;
  toggleDuManageMenu(null, false);
  const btn = document.getElementById('duManageBtn');
  if (btn) btn.focus();
});
(function bindDuManageMenu() {
  const menu = document.getElementById('duManageMenu');
  if (!menu) return;
  menu.addEventListener('click', e => {
    const item = e.target && e.target.closest ? e.target.closest('[data-du-key="purge_member"]') : null;
    if (item && !item.disabled) duManagePick('purge_member');
  });
})();
function duClearSelection() {
  duSelectedIds.clear();
  syncDuSelectionUi();
}
(function bindDuTable() {
  const tbl = document.getElementById('dcUsersTable');
  if (!tbl) return;
  tbl.addEventListener('change', e => {
    const t = e.target;
    if (!t) return;
    if (t.id === 'duSelectAll') {
      if (t.checked) DU_USERS.forEach((_, id) => duSelectedIds.add(id));
      else duSelectedIds.clear();
      syncDuSelectionUi();
    } else if (t.classList && t.classList.contains('du-row-cb')) {
      if (t.checked) duSelectedIds.add(t.dataset.ref); else duSelectedIds.delete(t.dataset.ref);
      syncDuSelectionUi();
    }
  });
  tbl.addEventListener('click', e => {
    const t = e.target;
    if (!t || !t.closest) return;
    if (t.closest('input, button, a, select, textarea, label')) return;
    const tr = t.closest('tr.du-row');
    if (!tr) return;
    const sel = window.getSelection ? String(window.getSelection()) : '';
    if (sel && sel.trim()) return;
    const id = tr.dataset.ref;
    if (e.ctrlKey || e.metaKey || e.shiftKey) {
      if (duSelectedIds.has(id)) duSelectedIds.delete(id); else duSelectedIds.add(id);
    } else if (duSelectedIds.size === 1 && duSelectedIds.has(id)) {
      duSelectedIds.clear();
    } else {
      duSelectedIds.clear();
      duSelectedIds.add(id);
    }
    syncDuSelectionUi();
  });
})();

/* ---------- 三态 / 搜索 / 主身份组 ---------- */
function setDuState(st) {
  DU_STATE.state = DU_STATES.some(([k]) => k === st) ? st : 'all';
  DU_STATE.page = 1;
  duSelectedIds.clear();
  loadKeysTab();
}
function onDuRoleChange(v) {
  DU_STATE.role = duRoleIdOf(v);
  duClearRoleResults('正在加载身份组成员…');
  loadKeysTab();
}
function duClearRoleResults(message) {
  DU_STATE.page = 1;
  duSelectedIds.clear();
  DU_USERS.clear();
  DU_LAST = null;
  renderDuStateSeg({});
  renderDuPagination(null, 0);
  document.getElementById('dcUsersTable').innerHTML =
    `<tbody><tr><td colspan="4" class="muted">${duEsc(message)}</td></tr></tbody>`;
  syncDuSelectionUi();
}
const DU_FILTER_OPTS = {
  ticket_filter: ['all', 'active_ticket', 'won_today', 'no_ticket'],
  debuff_filter: ['all', '0', '1_2', '3_plus'],
};
function onDuFilterChange(key, v) {
  const opts = DU_FILTER_OPTS[key];
  if (!opts) return;
  DU_STATE[key] = opts.includes(String(v)) ? String(v) : 'all';
  DU_STATE.page = 1;
  duSelectedIds.clear();
  loadKeysTab();
}
function duGoPage(pg) {
  const n = Math.min(DU_PAGE.pages, Math.max(1, Number(pg) || 1));
  if (n === DU_STATE.page) return;
  DU_STATE.page = n;
  duSelectedIds.clear();
  loadKeysTab();
}
function renderDuPagination(p, shown) {
  const host = document.getElementById('duPagination');
  const o = p && typeof p === 'object' ? p : {};
  const size = Math.max(1, Number(o.page_size) || DU_PAGE_SIZE);
  const total = Math.max(0, Number(o.filtered_total ?? o.total ?? shown) || 0);
  const pages = Math.max(1, Math.ceil(total / size));
  const page = Math.min(pages, Math.max(1, Number(o.page) || DU_STATE.page || 1));
  Object.assign(DU_PAGE, { page, pages, total });
  DU_STATE.page = page;
  if (!host) return;
  host.innerHTML = `<button type="button" class="btn btn-ghost btn-sm" data-du-page="${page - 1}" aria-label="上一页"${page <= 1 ? ' disabled' : ''}>上一页</button>
    <span class="du-page-txt tnum">${page} / ${pages} 页 · 筛选共 ${total} 人</span>
    <button type="button" class="btn btn-ghost btn-sm" data-du-page="${page + 1}" aria-label="下一页"${page >= pages ? ' disabled' : ''}>下一页</button>`;
}
(function bindDuPagination() {
  const host = document.getElementById('duPagination');
  if (!host) return;
  host.addEventListener('click', e => {
    const b = e.target && e.target.closest ? e.target.closest('[data-du-page]') : null;
    if (b && !b.disabled) duGoPage(b.getAttribute('data-du-page'));
  });
})();
function onDuSearchInput(v) {
  clearTimeout(_duSearchTimer);
  _duSearchTimer = setTimeout(() => {
    DU_STATE.q = String(v || '').trim();
    DU_STATE.page = 1;
    duSelectedIds.clear();
    loadKeysTab();
  }, 300);
}
function renderDuStateSeg(counts) {
  const seg = document.getElementById('duStateSeg');
  if (!seg) return;
  const c = counts || {};
  seg.innerHTML = DU_STATES.map(([k, label]) =>
    `<button type="button" role="tab" class="${DU_STATE.state === k ? 'active' : ''}" aria-selected="${DU_STATE.state === k}" data-du-state="${k}">${label} <span class="tnum du-seg-cnt">${duNum(c[k])}</span></button>`
  ).join('');
}
function duAvailableRoles(roles) {
  return (Array.isArray(roles) ? roles : []).filter(r => r && r.access !== 'blocked' && String(r.role_id || '').trim());
}
function duDefaultRole(list, minRanked) {
  const match = Number.isInteger(minRanked) && list.find(r => r.priority === minRanked);
  const role = match || list.find(r => r.access === 'whitelist' || r.access === 'ranked') || list[list.length - 1];
  return role ? String(role.role_id) : '';
}
function renderDuRoleSelect(roles, minRanked) {
  const list = duAvailableRoles(roles);
  if (!list.some(r => String(r.role_id) === DU_STATE.role)) {
    DU_STATE.role = duDefaultRole(list, minRanked);
    DU_STATE.page = 1;
    duSelectedIds.clear();
  }
  const sel = document.getElementById('duRoleSel');
  if (!sel) return;
  sel.disabled = !list.length;
  sel.innerHTML = list.map(r => `<option value="${duEsc(duRoleOptKey(r.role_id))}">${duEsc(admScrubText(admClean(r.name)) || '未命名身份组')}</option>`).join('');
  sel.value = duRoleOptKey(DU_STATE.role);
}
(function bindDuStateSeg() {
  const seg = document.getElementById('duStateSeg');
  if (!seg) return;
  seg.addEventListener('click', e => {
    const b = e.target && e.target.closest ? e.target.closest('[data-du-state]') : null;
    if (b) setDuState(b.getAttribute('data-du-state'));
  });
})();

async function loadKeysTab() {
  const seq = ++_duLoadSeq;
  try {
    /* 首次只读门禁配置，避免空 role_id 查询全表。最终默认值以 overview 为准。 */
    let role = DU_STATE.role;
    if (!role) {
      const gate = await api('/__zy/admin/primary-roles');
      if (seq !== _duLoadSeq) return;
      role = duDefaultRole(duAvailableRoles(gate.roles), gate.min_ranked_priority);
      if (!role) return renderKeysOverview({ primary_roles: [] });
      DU_STATE.page = 1;
    }
    const url = `/__zy/admin/keys-overview?state=${encodeURIComponent(DU_STATE.state)}&role_id=${encodeURIComponent(role)}` +
      `&ticket_filter=${encodeURIComponent(DU_STATE.ticket_filter)}&debuff_filter=${encodeURIComponent(DU_STATE.debuff_filter)}` +
      `&q=${encodeURIComponent(DU_STATE.q)}&page=${DU_STATE.page}&page_size=${DU_PAGE_SIZE}`;
    const d = await api(url);
    if (seq !== _duLoadSeq) return;
    return renderKeysOverview(d, role);
  } catch (e) {
    if (seq !== _duLoadSeq) return;
    if (!DU_LAST) duClearRoleResults('身份组成员加载失败，请刷新重试。');
    toast(e.message);
  }
}
function renderKeysOverview(d, queriedRole = DU_STATE.role) {
  try {
    renderDuRoleSelect(d.primary_roles, d.min_ranked_priority);
    if (!DU_STATE.role) return duClearRoleResults('暂无可用身份组，请在「身份组门禁」中添加或解除禁入。');
    if (DU_STATE.role !== queriedRole) {
      duClearRoleResults('正在加载身份组成员…');
      return loadKeysTab();
    }
    DU_LAST = d;
    /* 服务端已按 state / role / ticket / debuff / q 过滤并分页 */
    const list = [d.users, d.discord_users, d.items].find(Array.isArray) || [];
    const counts = d.counts || {
      normal: list.filter(u => duStateOf(u) === 'normal').length,
      risk: list.filter(u => duStateOf(u) === 'risk').length,
      banned: list.filter(u => duStateOf(u) === 'banned').length,
      expired: list.filter(u => duStateOf(u) === 'expired').length,
      all: list.length,
    };
    renderDuStateSeg(counts);
    renderDuPagination(d.pagination, list.length);
    const tf = document.getElementById('duTicketFilter');
    if (tf) tf.value = DU_STATE.ticket_filter;
    const df = document.getElementById('duDebuffFilter');
    if (df) df.value = DU_STATE.debuff_filter;
    syncDuActionsByState();
    DU_USERS = duIndexUsers(list);
    /* 同一引用在刷新后可能指向另一名成员，只保留删档标识未变的选中项 */
    duSelectedIds.forEach(id => { if (!duHeldPurgeTarget(id)) duSelectedIds.delete(id); });
    const rows = list.map(u => {
      const ref = duRef(u);
      const st = duStateOf(u);
      const isSel = duSelectedIds.has(ref);
      return `<tr class="du-row du-st-${st}${isSel ? ' selected' : ''}" data-ref="${duEsc(ref)}" aria-selected="${isSel}">
        <td class="du-cb-col"><input type="checkbox" class="du-row-cb du-cb" data-ref="${duEsc(ref)}" aria-label="选择 ${duEsc(duName(u))}"${isSel ? ' checked' : ''} /></td>
        <td>${duMemberCell(u)}</td>
        <td>${duDetailCell(u, st)}</td>
        <td>${duGrantCell(u)}</td>
      </tr>`;
    }).join('');
    document.getElementById('dcUsersTable').innerHTML =
      '<colgroup><col style="width:56px" /><col style="width:24%" /><col /><col style="width:28%" /></colgroup>' +
      '<thead><tr><th class="du-cb-col"><input type="checkbox" id="duSelectAll" class="du-cb" aria-label="全选成员" /></th><th>成员</th><th>状态与详情</th><th>当锅额度 / 今日已用</th></tr></thead><tbody>' +
      (rows || `<tr><td colspan="4" class="muted">${DU_PAGE.total ? '本页暂无成员' : '当前筛选下暂无成员'}</td></tr>`) + '</tbody>';
    syncDuSelectionUi();
  } catch (e) { toast(e.message); }
}

/* ---------- 批量 / 单人操作 ---------- */
function duBatchResultText(r, n, okText) {
  const num = v => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  const succeeded = num(r && r.succeeded);
  const failed = num(r && r.failed);
  const processed = num(r && r.processed) ?? n;
  const msg = r && typeof r.message === 'string' ? r.message.trim() : '';
  if ((failed != null && failed > 0) || succeeded === 0) {
    return admScrubText(msg || `已完成 ${succeeded ?? 0}/${processed} 人操作，${failed ?? (processed - (succeeded ?? 0))} 人失败`);
  }
  if (msg) return admScrubText(msg);
  if (succeeded != null) return `${okText}（成功 ${succeeded}/${processed}）`;
  return okText;
}
async function duBatch(action) {
  const n = duSelectedIds.size;
  if (!n || DU_BUSY || !DU_ACTION_LABELS[action]) return;
  if (action === 'purge_member') { await duPurgeMembers(); return; }
  const ids = duTargetsOf([...duSelectedIds]);
  if (!ids.length) { toast('选中的成员缺少有效目标标识'); return; }
  const body = { discord_ids: ids, action };
  if (action === 'ban') { openBanReasonModal(); return; }
  if (action === 'add_debuff') { duAddDebuff(); return; }
  if (action === 'reset_key' && !confirm(`确认为选中的 ${n} 位成员重置 Key？旧 Key 将立即失效，今日已用次数保留。`)) return;
  if (action === 'kick_delete' && !confirm(`确认踢出选中的 ${n} 位成员？其登录与 Key 将被清除，需重新登录门户。`)) return;
  DU_BUSY = true;
  syncDuSelectionUi();
  try {
    const r = await api('/__zy/admin/discord-users/batch', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
    });
    toast(duBatchResultText(r, n, `已对 ${n} 位成员执行「${DU_ACTION_LABELS[action]}」`));
    await loadKeysTab();
  } catch (e) { toast(e.message); }
  finally {
    DU_BUSY = false;
    syncDuSelectionUi();
  }
}
async function duPurgeMembers() {
  const ids = [...new Set([...duSelectedIds].map(duHeldPurgeTarget).filter(Boolean))];
  /* 人数以实际提交的稳定标识为准，确认提示与删除范围保持一致 */
  const n = ids.length;
  if (!n) { toast('选中的成员缺少有效目标标识'); return; }
  if (!confirm(`确认彻底删除选中的 ${n} 位成员档案与云端布局？该操作需二次验证，将永久清除成员档案、登录态、Key 与门户云端面板布局（不可撤销）。`)) return;
  DU_BUSY = true;
  syncDuSelectionUi();
  try {
    const r = await api('/__zy/admin/discord-users/batch', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ discord_ids: ids, action: 'purge_member' })
    });
    duSelectedIds.clear();
    syncDuSelectionUi();
    toast(duBatchResultText(r, n, `已对 ${n} 位成员执行「${DU_ACTION_LABELS.purge_member}」`));
    await loadKeysTab();
  } catch (e) { toast(e.message); }
  finally {
    DU_BUSY = false;
    syncDuSelectionUi();
  }
}
async function duRunTargetsBatch(body, n, okText) {
  const targets = duTargetsOf(body.targets || body.discord_ids || []);
  if (!targets.length) { toast('选中的成员缺少有效目标标识，无法提交批量操作'); return; }
  body.targets = targets;
  body.discord_ids = targets;
  DU_BUSY = true;
  syncDuSelectionUi();
  try {
    const r = await api('/__zy/admin/discord-users/batch', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
    });
    toast(duBatchResultText(r, targets.length, okText));
    await loadKeysTab();
  } catch (e) { toast(e.message); }
  finally {
    DU_BUSY = false;
    syncDuSelectionUi();
  }
}
async function duAddDebuff() {
  const refs = [...duSelectedIds];
  const n = refs.length;
  if (!n || DU_BUSY) return;
  const presets = ['违规刷量', '水字滥用', '共享 Key', '管理员调整'];
  const reason = typeof admAskReason === 'function'
    ? await admAskReason({ title: '加 1 层 DEBUFF', text: `将为选中的 ${n} 位成员各增加 1 层 DEBUFF`, presets, required: true, danger: true, confirmText: '确认加层' })
    : prompt(`为选中的 ${n} 位成员各增加 1 层 DEBUFF，请输入原因：`, '管理员调整');
  if (reason == null) return;
  const why = String(reason).trim();
  if (!why) { toast('请填写原因'); return; }
  await duRunTargetsBatch({ targets: refs, action: 'add_debuff', reason: why }, n, `已为 ${n} 位成员加 1 层 DEBUFF`);
}
