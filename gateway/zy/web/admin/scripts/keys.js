/* ==================== 2. 用户管理 ==================== */
/* ---------- 三态成员列表 + 主身份组筛选 + 底部均匀操作面板 ---------- */
const duSelectedIds = new Set();
let DU_USERS = new Map();
let DU_BUSY = false;
let DU_LAST = null;
const DU_STATE = { state: 'all', role: '', q: '', ticket_filter: 'all', debuff_filter: 'all', page: 1 };
const DU_PAGE_SIZE = 100;
const DU_PAGE = { page: 1, pages: 1, total: 0 };
let _duLoadSeq = 0;
let _duSearchTimer = null;
const DU_STATES = [['all', '全部'], ['normal', '正常'], ['risk', '风险'], ['banned', '封禁'], ['expired', '到期归档']];
const DU_ACTION_LABELS = {
  reverify: '复核', clear_risk: '清风险', clear_penalties: '清DEBUFF', reset_key: '重置Key',
  ban: '封禁', unban: '解封', kick_delete: '踢出重登', add_debuff: '加 1 层 DEBUFF',
};
const DU_DEFAULT_BUCKETS = ['pg-gemini-4-carbon', 'pg-gemini-4-neon', 'pg-gemini-3.1-pro-preview'];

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
/* 行引用：不透明 member_ref 优先，其次 @username；两者皆无时分配带前缀的临时唯一标识。
   临时标识按对象缓存，保证同一对象多次调用结果一致（Map 键与 DOM data-ref 对齐），
   且绝不使用纯数字 discord_id，避免原始 ID 进入 DOM 属性。 */
const DU_ANON_REFS = new WeakMap();
let DU_ANON_SEQ = 0;
function duRef(u) {
  if (!u) return '';
  const code = admClean(u.member_ref);
  if (code) return code;
  const uname = admClean(u.username).replace(/^@/, '');
  if (uname && !ADM_RAW_ID_RE.test(uname) && !admHasInlineRawId(uname)) return '@' + uname;
  if (typeof u === 'object') {
    let ref = DU_ANON_REFS.get(u);
    if (!ref) {
      ref = '_anon_' + (++DU_ANON_SEQ).toString(36) + Math.random().toString(36).slice(2, 8);
      DU_ANON_REFS.set(u, ref);
    }
    return ref;
  }
  return '_anon_' + Math.random().toString(36).slice(2);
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
function duAvatarHtml(u, cls) {
  if (typeof admAvatarHtml === 'function') return admAvatarHtml(u, duName(u), cls);
  const name = duName(u);
  const raw = String(u && u.avatar_url || '').trim();
  const url = ((raw.startsWith('/__zy/admin/avatar/') || raw.startsWith('/api/portal/avatar/')) && !raw.includes('..') && !raw.includes('\\')) ? raw : '';
  const ini = (Array.from(String(name).replace(/^[@#]+/, '').trim())[0] || '未').toUpperCase();
  const fb = `<span class="du-avatar-ini">${duEsc(ini)}</span>`;
  const img = url ? `<img src="${duEsc(url)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer" onerror="this.remove()" />` : '';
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
  DU_STATE.role = String(v || '');
  DU_STATE.page = 1;
  duSelectedIds.clear();
  loadKeysTab();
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
function findDefaultRoleId(roles) {
  const list = (Array.isArray(roles) ? roles : []).filter(r => r && r.access !== 'blocked');
  if (!list.length) return '';
  const req = list.find(r => r.access === 'required');
  if (req) return String(req.role_id || req.id || '');
  const last = list[list.length - 1];
  return last ? String(last.role_id || last.id || '') : '';
}
function renderDuRoleSelect(roles) {
  const sel = document.getElementById('duRoleSel');
  if (!sel) return;
  const list = (Array.isArray(roles) ? roles : []).filter(r => r && r.access !== 'blocked');
  if (!list.length) {
    sel.innerHTML = '<option value="">无可用身份组</option>';
    sel.value = '';
    DU_STATE.role = '';
    return;
  }
  sel.innerHTML = list.map(r => {
    const id = String(r.role_id || r.id || '');
    return id ? `<option value="${duEsc(id)}">${duEsc(r.name || id)}</option>` : '';
  }).join('');
  const defRole = findDefaultRoleId(list);
  if (DU_STATE.role && list.some(r => String(r.role_id || r.id) === DU_STATE.role)) {
    sel.value = DU_STATE.role;
  } else {
    sel.value = defRole;
    DU_STATE.role = defRole;
  }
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
  const url = `/__zy/admin/keys-overview?state=${encodeURIComponent(DU_STATE.state)}&role_id=${encodeURIComponent(DU_STATE.role)}` +
    `&ticket_filter=${encodeURIComponent(DU_STATE.ticket_filter)}&debuff_filter=${encodeURIComponent(DU_STATE.debuff_filter)}` +
    `&q=${encodeURIComponent(DU_STATE.q)}&page=${DU_STATE.page}&page_size=${DU_PAGE_SIZE}`;
  try {
    const d = await api(url);
    if (seq !== _duLoadSeq) return;
    DU_LAST = d;
    renderKeysOverview(d);
  } catch (e) { toast(e.message); }
}
function renderKeysOverview(d) {
  try {
    const users = Array.isArray(d.users) ? d.users : (Array.isArray(d.discord_users) ? d.discord_users : (Array.isArray(d.items) ? d.items : []));
    /* 服务端已按 state / role / ticket / debuff / q 过滤并分页 */
    const list = users;
    const counts = d.counts || {
      normal: users.filter(u => duStateOf(u) === 'normal').length,
      risk: users.filter(u => duStateOf(u) === 'risk').length,
      banned: users.filter(u => duStateOf(u) === 'banned').length,
      expired: users.filter(u => duStateOf(u) === 'expired').length,
      all: users.length,
    };
    renderDuStateSeg(counts);
    const prevRole = DU_STATE.role;
    renderDuRoleSelect(d.primary_roles);
    /* 默认身份组被自动选中时，按新身份组重新拉取，保证列表与下拉一致 */
    if (DU_STATE.role !== prevRole) {
      DU_STATE.page = 1;
      duSelectedIds.clear();
      loadKeysTab();
      return;
    }
    renderDuPagination(d.pagination, list.length);
    const tf = document.getElementById('duTicketFilter');
    if (tf) tf.value = DU_STATE.ticket_filter;
    const df = document.getElementById('duDebuffFilter');
    if (df) df.value = DU_STATE.debuff_filter;
    syncDuActionsByState();
    DU_USERS = new Map(list.map(u => [duRef(u), u]));
    duSelectedIds.forEach(id => { if (!DU_USERS.has(id)) duSelectedIds.delete(id); });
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
function duBucketChoices() {
  const fromLast = DU_LAST && Array.isArray(DU_LAST.buckets) && DU_LAST.buckets.length
    ? DU_LAST.buckets.filter(b => !(b && typeof b === 'object' && b.enabled === false))
      .map(b => String((b && (b.bucket_id || b.id)) || b || '')).filter(Boolean)
    : [];
  return fromLast.length ? fromLast : DU_DEFAULT_BUCKETS.slice();
}
async function duBatchGrantDirect() {
  const refs = [...duSelectedIds];
  const n = refs.length;
  if (!n || DU_BUSY) return;
  const buckets = duBucketChoices();
  const listTxt = buckets.map((b, i) => `${i + 1}. ${b}`).join('\n');
  const pick = prompt(`批量直发 · 第 1 步：选择模型池（输入序号或池 ID）\n${listTxt}`, '1');
  if (pick == null) return;
  const pk = String(pick).trim();
  const idx = /^\d+$/.test(pk) ? Number(pk) - 1 : -1;
  const bucket_id = idx >= 0 && idx < buckets.length ? buckets[idx] : pk;
  if (!bucket_id) { toast('未选择模型池'); return; }
  const qRaw = prompt(`批量直发 · 第 2 步：每人额度（次数，正整数）\n模型池：${bucket_id}`, '10');
  if (qRaw == null) return;
  const quota = Number(String(qRaw).trim());
  if (!Number.isInteger(quota) || quota < 1) { toast('额度必须为正整数'); return; }
  const eRaw = prompt('批量直发 · 第 3 步：过期策略\n留空或输入 cycle = 跟随本周期重置\n输入分钟数（1~10080）= 自定义时长', 'cycle');
  if (eRaw == null) return;
  const ev = String(eRaw).trim().toLowerCase();
  const body = { targets: refs, action: 'grant_direct', bucket_id, quota, expire_mode: 'cycle' };
  let expTxt = '跟随本周期';
  if (ev && ev !== 'cycle') {
    const mins = Number(ev);
    if (!Number.isInteger(mins) || mins < 1 || mins > 10080) { toast('有效期必须为 1 至 10080 分钟'); return; }
    body.expire_mode = 'custom';
    body.duration_minutes = mins;
    expTxt = `${mins} 分钟`;
  }
  const validTargets = duTargetsOf([...duSelectedIds]);
  const count = validTargets.length;
  if (!count) { toast('选中的成员缺少有效目标标识'); return; }
  if (!confirm(`确认为选中的 ${count} 位成员直发饭票？\n模型池：${bucket_id}\n每人额度：${quota}\n有效期：${expTxt}`)) return;
  await duRunTargetsBatch(body, count, '已为 ' + count + ' 位成员直发 ' + bucket_id + ' × ' + quota);
}
function duGrantDirect() {
  if (duSelectedIds.size !== 1) { toast('直发饭票仅支持单选 1 位成员'); return; }
  const selU = DU_USERS.get([...duSelectedIds][0]) || {};
  const uname = admClean(selU.username).replace(/^@/, '');
  const targetCode = (uname && !ADM_RAW_ID_RE.test(uname) && !admHasInlineRawId(uname))
    ? '@' + uname
    : (admClean(selU.member_ref) || '');
  /* 统一入口：openGrantDirectModal 会重置有效期为「本周期」并刷新到期预估 */
  if (typeof openGrantDirectModal === 'function') openGrantDirectModal();
  else {
    if (typeof gdResetExpire === 'function') gdResetExpire();
    openModal('modalGrantDirect');
  }
  const sel = document.getElementById('gdBucketId');
  if (sel && !sel.options.length) {
    const lastBuckets = DU_LAST && Array.isArray(DU_LAST.buckets) && DU_LAST.buckets.length
      ? DU_LAST.buckets.map(b => String((b && (b.bucket_id || b.id)) || b || '')).filter(Boolean)
      : [];
    sel.innerHTML = (lastBuckets.length ? lastBuckets : DU_DEFAULT_BUCKETS).map(b => `<option value="${duEsc(b)}">${duEsc(b)}</option>`).join('');
  }
  const inp = document.getElementById('gdDiscordId');
  if (inp) inp.value = targetCode;
}

/* ---------- 封禁理由弹窗 ---------- */
function openBanReasonModal() {
  const n = duSelectedIds.size;
  if (!n) return;
  const t = document.getElementById('banTargetText');
  if (t) {
    if (n === 1) {
      const u = DU_USERS.get([...duSelectedIds][0]) || {};
      t.innerHTML = `即将封禁 <b>${duEsc(duName(u))}</b>，封禁后进入「封禁」列表。`;
    } else {
      t.innerHTML = `即将封禁 <b class="tnum">${n}</b> 位成员，封禁后进入「封禁」列表。`;
    }
  }
  const inp = document.getElementById('banReasonInput');
  if (inp) inp.value = '';
  banSyncPills();
  openModal('modalBanReason');
  setTimeout(() => { if (inp) inp.focus(); }, 60);
}
function banPickReason(btn) {
  const inp = document.getElementById('banReasonInput');
  if (inp && btn) inp.value = btn.dataset.reason || '';
  banSyncPills();
}
function banSyncPills() {
  const v = String((document.getElementById('banReasonInput') || {}).value || '').trim();
  document.querySelectorAll('#banReasonPills .ban-pill').forEach(b => b.classList.toggle('active', b.dataset.reason === v));
}
async function confirmBan() {
  const ids = [...duSelectedIds];
  if (!ids.length || DU_BUSY) return;
  const targets = duTargetsOf(ids);
  if (!targets.length) { toast('选中的成员缺少有效目标标识，无法提交封禁'); return; }
  const reason = String((document.getElementById('banReasonInput') || {}).value || '').trim();
  const body = { discord_ids: targets, targets, action: 'ban' };
  if (reason) body.ban_reason = reason;
  const btn = document.getElementById('banConfirmBtn');
  if (btn) btn.disabled = true;
  DU_BUSY = true;
  syncDuSelectionUi();
  try {
    const r = await api('/__zy/admin/discord-users/batch', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body)
    });
    closeModal('modalBanReason');
    ids.forEach(id => duSelectedIds.delete(id));
    toast(duBatchResultText(r, targets.length, `已封禁 ${targets.length} 人`));
    await loadKeysTab();
  } catch (e) { toast(e.message); }
  finally {
    DU_BUSY = false;
    if (btn) btn.disabled = false;
    syncDuSelectionUi();
  }
}

/* ---------- 身份组（自由编辑 + 上下调序） ---------- */
let PR_ROLES = [];
const PR_ACCESS = [['normal', '普通'], ['required', '必选'], ['blocked', '禁入']];
function prRowHtml(r, i, all) {
  const acc = PR_ACCESS.some(([k]) => k === r.access) ? r.access : 'normal';
  const last = (all ? all.length : PR_ROLES.length) - 1;
  /* 两行 × 4 列：[上移 名称 RoleID 删除] / [下移 准入 优先级 删除]，删除按钮跨两行 */
  return `<div class="pr-row" data-pr-index="${i}">
    <button type="button" class="btn btn-ghost btn-sm pr-move pr-move-up" data-pr-move="up" data-pr-index="${i}" aria-label="上移"${i === 0 ? ' disabled' : ''}>↑</button>
    <input class="pr-name" placeholder="名称" maxlength="40" value="${duEsc(r.name || '')}" aria-label="名称" />
    <input class="mono pr-id" placeholder="Role ID" inputmode="numeric" value="${duEsc(r.role_id || '')}" aria-label="Role ID" />
    <button type="button" class="btn btn-ghost btn-sm pr-del" data-pr-remove="${i}" aria-label="删除" title="删除"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button>
    <button type="button" class="btn btn-ghost btn-sm pr-move pr-move-down" data-pr-move="down" data-pr-index="${i}" aria-label="下移"${i === last ? ' disabled' : ''}>↓</button>
    <select class="pr-access" aria-label="准入">${PR_ACCESS.map(([k, l]) => `<option value="${k}"${k === acc ? ' selected' : ''}>${l}</option>`).join('')}</select>
    <input class="pr-prio tnum" type="number" placeholder="优先级" value="${duEsc(r.priority ?? i + 1)}" aria-label="优先级" />
  </div>`;
}
function prCollect() {
  return [...document.querySelectorAll('#prRolesList .pr-row')].map(row => ({
    role_id: String(row.querySelector('.pr-id').value || '').trim(),
    name: String(row.querySelector('.pr-name').value || '').trim(),
    priority: Number(row.querySelector('.pr-prio').value || 0),
    access: row.querySelector('.pr-access').value || 'normal',
  }));
}
function renderPrimaryRolesEditor() {
  const box = document.getElementById('prRolesList');
  if (!box) return;
  box.innerHTML = PR_ROLES.length ? PR_ROLES.map(prRowHtml).join('') : '<div class="muted pr-empty">暂无身份组，点击下方新增</div>';
}
let PR_LOADED = false;
function prSetEditable(on) {
  const save = document.getElementById('prSaveBtn');
  if (save) save.disabled = !on;
  document.querySelectorAll('#modalPrimaryRoles .pr-add').forEach(b => { b.disabled = !on; });
}
async function openPrimaryRolesModal() {
  PR_LOADED = false;
  PR_ROLES = [];
  prSetEditable(false);
  renderPrimaryRolesEditor();
  openModal('modalPrimaryRoles');
  try {
    const r = await api('/__zy/admin/primary-roles');
    PR_ROLES = Array.isArray(r && r.roles) ? r.roles : (Array.isArray(r) ? r : []);
    renderPrimaryRolesEditor();
    PR_LOADED = true;
    prSetEditable(true);
  } catch (e) {
    PR_LOADED = false;
    prSetEditable(false);
    const box = document.getElementById('prRolesList');
    if (box) box.innerHTML = '<div class="muted pr-empty">身份组加载失败，请关闭后重试</div>';
    toast(`身份组加载失败：${e.message}`);
  }
}
function addPrimaryRoleRow() {
  if (!PR_LOADED) return;
  PR_ROLES = prCollect();
  PR_ROLES.push({ role_id: '', name: '', priority: PR_ROLES.length + 1, access: 'normal' });
  renderPrimaryRolesEditor();
}
(function bindPrimaryRoles() {
  const box = document.getElementById('prRolesList');
  if (!box) return;
  box.addEventListener('click', e => {
    if (!PR_LOADED || !e.target || !e.target.closest) return;
    const mv = e.target.closest('[data-pr-move]');
    if (mv) {
      if (mv.disabled) return;
      PR_ROLES = prCollect();
      const i = Number(mv.getAttribute('data-pr-index'));
      const j = mv.getAttribute('data-pr-move') === 'up' ? i - 1 : i + 1;
      if (!Number.isInteger(i) || j < 0 || j >= PR_ROLES.length) return;
      /* 只互换两条的优先级数值，保留 10 / 20 / 30… 等原始阶梯，不再整表重编号 */
      const tmpPrio = PR_ROLES[i].priority;
      PR_ROLES[i].priority = PR_ROLES[j].priority;
      PR_ROLES[j].priority = tmpPrio;
      [PR_ROLES[i], PR_ROLES[j]] = [PR_ROLES[j], PR_ROLES[i]];
      renderPrimaryRolesEditor();
      const again = box.querySelector(`.pr-row[data-pr-index="${j}"] [data-pr-move="${mv.getAttribute('data-pr-move')}"]`);
      if (again && !again.disabled) again.focus();
      return;
    }
    const b = e.target.closest('[data-pr-remove]');
    if (!b) return;
    PR_ROLES = prCollect();
    PR_ROLES.splice(Number(b.getAttribute('data-pr-remove')), 1);
    renderPrimaryRolesEditor();
  });
})();
async function savePrimaryRoles() {
  if (!PR_LOADED) { toast('身份组尚未加载成功，无法保存'); return; }
  const roles = prCollect().filter(r => r.role_id);
  const badRole = roles.find(r => !/^[1-9][0-9]{0,19}$/.test(r.role_id) || BigInt(r.role_id) >= 18446744073709551616n);
  if (badRole) { toast(`Role ID 无效：${badRole.role_id}（须为非零开头的 1~20 位纯数字且小于 2^64）`); return; }
  const btn = document.getElementById('prSaveBtn');
  if (btn) btn.disabled = true;
  try {
    await api('/__zy/admin/primary-roles', {
      method: 'PUT', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ roles })
    });
    toast('身份组已保存，全站即刻生效');
    closeModal('modalPrimaryRoles');
    loadKeysTab();
  } catch (e) { toast(e.message); }
  finally { if (btn) btn.disabled = !PR_LOADED; }
}
