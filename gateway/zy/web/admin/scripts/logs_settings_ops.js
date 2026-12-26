/* ==================== 共享：脱敏成员身份（display_name / sub_label / member_ref / 本地头像代理） ==================== */
/* 契约 2.1：页面文字、DOM 属性、输入框、Toast 中 0 处出现 15~22 位纯数字 Discord ID */
const ADM_RAW_ID_RE = /^\d{15,22}$/;
const ADM_RAW_ID_INLINE_RE = /(^|[^\d])\d{15,22}(?!\d)/g;
function admClean(v) {
  const s = String(v == null ? '' : v).trim();
  return ADM_RAW_ID_RE.test(s) ? '' : s;
}
/* 兜底：把任意文本中夹带的 15~22 位纯数字串遮蔽，防止后端旧文案透出真实 ID */
function admScrubText(s) {
  return String(s == null ? '' : s).replace(ADM_RAW_ID_INLINE_RE, (m, pre) => `${pre}***`);
}
function admDisplayName(u) {
  if (!u) return '未命名成员';
  const uname = admClean(u.username).replace(/^@/, '');
  const raw = admClean(u.display_name) || admClean(u.global_name) || (uname && !ADM_RAW_ID_RE.test(uname) ? uname : '') || admClean(u.key_name) || '未命名成员';
  if (/^\d{15,22}$/.test(raw)) return '未命名成员';
  return admScrubText(raw);
}
function admSubLabel(u) {
  if (!u) return '';
  const uname = admClean(u.username).replace(/^@/, '');
  if (!uname || ADM_RAW_ID_RE.test(uname)) return '';
  const cleanUname = admScrubText(uname);
  return cleanUname ? '@' + cleanUname : '';
}
/* 行选择 / 批量 / 直发统一使用不透明引用：member_ref 优先，其次 @username */
/* ADM_RAW_ID_INLINE_RE 带 g 标志，.test() 会累积 lastIndex；每次检测前复位，避免对不同字符串出现漏判 */
function admHasInlineRawId(s) {
  ADM_RAW_ID_INLINE_RE.lastIndex = 0;
  const hit = ADM_RAW_ID_INLINE_RE.test(String(s == null ? '' : s));
  ADM_RAW_ID_INLINE_RE.lastIndex = 0;
  return hit;
}
const ADM_ANON_REFS = new WeakMap();
let ADM_ANON_SEQ = 0;
function admRef(u) {
  if (!u) return '';
  const ref = admClean(u.member_ref);
  if (ref) return ref;
  const uname = admClean(u.username).replace(/^@/, '');
  if (uname && !ADM_RAW_ID_RE.test(uname) && !admHasInlineRawId(uname)) return '@' + uname;
  if (typeof u === 'object') {
    let r = ADM_ANON_REFS.get(u);
    if (!r) {
      r = '_anon_' + (++ADM_ANON_SEQ).toString(36) + Math.random().toString(36).slice(2, 8);
      ADM_ANON_REFS.set(u, r);
    }
    return r;
  }
  return '_anon_' + Math.random().toString(36).slice(2);
}
/* 头像仅允许站内代理路径（/__zy/admin/avatar/... 或 /api/portal/avatar/...），禁止直连 Discord CDN（URL 内含真实 ID） */
function admSafeAvatar(url) {
  const u = String(url || '').trim();
  /* 含原始 15~22 位数字 ID 的头像地址一律拒绝，避免 ID 泄漏到页面 */
  if (/\d{15,22}/.test(u)) return '';
  if ((u.startsWith('/__zy/admin/avatar/') || u.startsWith('/api/portal/avatar/')) && !u.includes('..') && !u.includes('\\')) return u;
  return '';
}
function admInitial(name) {
  const s = String(name || '').trim().replace(/^[@#]+/, '').trim();
  return (Array.from(s)[0] || '未').toUpperCase();
}
function admAvatarHtml(u, name, cls) {
  const url = admSafeAvatar(u && u.avatar_url);
  const ini = admInitial(name || admDisplayName(u));
  const fb = `<span class="du-avatar-ini">${escAttr(ini)}</span>`;
  /* 加载失败直接移除 <img>，露出下层浅青圆底首字 */
  const img = url ? `<img src="${escAttr(url)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer" onerror="this.remove()" />` : '';
  return `<span class="du-avatar${cls ? ' ' + cls : ''}" aria-hidden="true">${fb}${img}</span>`;
}
function admMemberHtml(u, name, extraCls, opts) {
  const rawNm = String(name || admDisplayName(u));
  const nm = /^\d{15,22}$/.test(rawNm) ? '未命名成员' : admScrubText(rawNm);
  const sub = opts && opts.noSub ? '' : admSubLabel(u);
  return `<div class="du-member${extraCls ? ' ' + extraCls : ''}">${admAvatarHtml(u, nm)}<span class="du-member-name" title="${escAttr(nm)}">${escAttr(nm)}</span>${sub ? `<span class="du-member-sub mono" title="${escAttr(sub)}">${escAttr(sub)}</span>` : ''}</div>`;
}

/* ---------- 共享：批量结果文案 ---------- */
function admBatchSummary(r, n, okText) {
  const num = v => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  const succeeded = num(r && r.succeeded);
  const failed = num(r && r.failed);
  const skipped = num(r && r.skipped) ?? (Array.isArray(r && r.skipped) ? r.skipped.length : null);
  const processed = num(r && r.processed) ?? n;
  const msg = r && typeof r.message === 'string' ? admScrubText(r.message.trim()) : '';
  const skipTxt = skipped ? `，${skipped} 项已处理跳过` : '';
  if ((failed != null && failed > 0) || succeeded === 0) {
    return msg || `已完成 ${succeeded ?? 0}/${processed} 项，${failed ?? (processed - (succeeded ?? 0))} 项失败${skipTxt}`;
  }
  if (msg) return msg;
  if (succeeded != null) return `${okText}（成功 ${succeeded}/${processed}${skipTxt}）`;
  return okText;
}
function admPostJson(url, body) {
  return api(url, { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body) });
}

/* ---------- 共享：分页条（data-pager 委托点击） ---------- */
const ADM_PAGERS = {};
function admPageMeta(p, fallbackSize) {
  const o = p && typeof p === 'object' ? p : {};
  const size = Math.max(1, Number(o.page_size) || fallbackSize || 100);
  const total = Math.max(0, Number(o.total ?? o.filtered_total ?? 0) || 0);
  const pages = Math.max(1, Math.ceil(total / size));
  const page = Math.min(pages, Math.max(1, Number(o.page) || 1));
  return { page, size, total, pages };
}
function renderAdmPager(hostId, key, meta, onGo) {
  const host = document.getElementById(hostId);
  if (!host) return;
  ADM_PAGERS[key] = onGo;
  const m = meta || { page: 1, pages: 1, total: 0 };
  host.innerHTML = `<div class="adv-pager" data-pager="${escAttr(key)}">
    <button type="button" class="btn btn-ghost btn-sm" data-page-go="${m.page - 1}" aria-label="上一页"${m.page <= 1 ? ' disabled' : ''}><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="m15 6-6 6 6 6"/></svg></button>
    <span class="adv-pager-txt tnum">${m.page} / ${m.pages} 页 · 共 ${m.total} 条</span>
    <button type="button" class="btn btn-ghost btn-sm" data-page-go="${m.page + 1}" aria-label="下一页"${m.page >= m.pages ? ' disabled' : ''}><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg></button>
  </div>`;
}
document.addEventListener('click', e => {
  const b = e.target && e.target.closest ? e.target.closest('[data-pager] [data-page-go]') : null;
  if (!b || b.disabled) return;
  const fn = ADM_PAGERS[b.closest('[data-pager]').getAttribute('data-pager')];
  const pg = Number(b.getAttribute('data-page-go'));
  if (typeof fn === 'function' && Number.isInteger(pg) && pg >= 1) fn(pg);
});
/* 输入防抖 */
function admDebounce(fn, ms) {
  let t = null;
  const debounced = (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms || 300); };
  debounced.cancel = () => { clearTimeout(t); t = null; };
  return debounced;
}

/* ---------- 共享：原因输入弹窗（替代 prompt，液态玻璃） ---------- */
const ADM_REASON = { resolve: null, required: false };
function admAskReason(opts) {
  const o = opts || {};
  return new Promise(resolve => {
    if (ADM_REASON.resolve) ADM_REASON.resolve(null);
    ADM_REASON.resolve = resolve;
    ADM_REASON.required = !!o.required;
    const set = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
    set('admReasonTitle', o.title || '填写原因');
    const t = document.getElementById('admReasonTarget');
    if (t) t.innerHTML = o.html || escAttr(o.text || '');
    const pills = document.getElementById('admReasonPills');
    if (pills) {
      const list = Array.isArray(o.presets) ? o.presets : [];
      pills.innerHTML = list.map(p => `<button type="button" class="ban-pill" data-reason="${escAttr(p)}">${escAttr(p)}</button>`).join('');
      pills.classList.toggle('hidden', !list.length);
    }
    const inp = document.getElementById('admReasonInput');
    if (inp) {
      inp.value = o.value || '';
      inp.placeholder = o.placeholder || (o.required ? '请输入原因（必填）' : '原因（选填）');
    }
    const btn = document.getElementById('admReasonConfirmBtn');
    if (btn) {
      btn.textContent = o.confirmText || '确认';
      btn.className = 'btn ' + (o.danger ? 'btn-red' : 'btn-primary');
    }
    admReasonSyncPills();
    openModal('modalAdmReason');
    setTimeout(() => { if (inp) inp.focus(); }, 60);
  });
}
function admReasonSyncPills() {
  const v = String((document.getElementById('admReasonInput') || {}).value || '').trim();
  document.querySelectorAll('#admReasonPills .ban-pill').forEach(b => b.classList.toggle('active', b.dataset.reason === v));
}
function admReasonDone(ok) {
  const inp = document.getElementById('admReasonInput');
  const v = inp ? String(inp.value || '').trim() : '';
  if (inp) inp.value = '';
  if (ok && ADM_REASON.required && !v) { toast('请填写原因'); if (inp) inp.focus(); return; }
  const fn = ADM_REASON.resolve;
  ADM_REASON.resolve = null;
  closeModal('modalAdmReason');
  if (fn) fn(ok ? v : null);
}
document.addEventListener('click', e => {
  const p = e.target && e.target.closest ? e.target.closest('#admReasonPills .ban-pill') : null;
  if (!p) return;
  const inp = document.getElementById('admReasonInput');
  if (inp) inp.value = p.dataset.reason || '';
  admReasonSyncPills();
});

/* ==================== 6.5. 用户审计 · 违规调控（复合筛选 + 多选 + 底部浮动批量坞） ==================== */
const SEC_PEN = { filter: 'all', q: '', page: 1, pageSize: 100, items: new Map(), sel: new Set(), busy: false, seq: 0 };
const SEC_PEN_FILTERS = [['all', '全部'], ['has_debuff', '有 DEBUFF'], ['frozen', '已冻结'], ['has_code_strike', '防码告警'], ['banned', '已封禁']];
const SEC_PEN_LABELS = {
  sub_debuff: '-1 层', clear_debuff: '清零 DEBUFF', add_debuff: '+1 层', clear_code_strikes: '清防码',
  unfreeze: '解冻', unban: '解封', freeze_apply: '冻结申请', ban: '封禁',
};
const SEC_PEN_CAP = 4;
async function loadSecurityTab() {
  const penaltyView = document.getElementById('auditPenaltyView');
  const showPenalty = penaltyView && !penaltyView.classList.contains('hidden');
  await Promise.all([loadAppealsList(), showPenalty ? loadPenaltiesList() : Promise.resolve()]);
}
function renderPenFilterSeg() {
  const seg = document.getElementById('penFilterSeg');
  if (!seg) return;
  seg.innerHTML = SEC_PEN_FILTERS.map(([k, l]) =>
    `<button type="button" role="tab" class="${SEC_PEN.filter === k ? 'active' : ''}" aria-selected="${SEC_PEN.filter === k}" data-pen-filter="${k}">${l}</button>`
  ).join('');
}
async function loadPenaltiesList(page) {
  if (page) SEC_PEN.page = page;
  renderPenFilterSeg();
  const qs = new URLSearchParams({ filter: SEC_PEN.filter, page: String(SEC_PEN.page), page_size: String(SEC_PEN.pageSize) });
  if (SEC_PEN.q) qs.set('q', SEC_PEN.q);
  const seq = ++SEC_PEN.seq;
  try {
    const r = await api(`/__zy/admin/security/penalties?${qs.toString()}`);
    if (seq !== SEC_PEN.seq) return;
    const list = Array.isArray(r && r.items) ? r.items : (Array.isArray(r && r.penalized_users) ? r.penalized_users : []);
    const meta = admPageMeta(r && r.pagination, SEC_PEN.pageSize);
    if (!r || !r.pagination) meta.total = list.length;
    SEC_PEN.page = meta.page;
    renderPenalizedTable(list);
    renderAdmPager('penPager', 'penalties', { ...meta, pages: Math.max(1, Math.ceil(meta.total / meta.size)) }, pg => loadPenaltiesList(pg));
  } catch (e) { toast(e.message); }
}
function secPenStateBadges(u) {
  const out = [];
  if (u.is_banned || u.state === 'banned') out.push('<span class="badge b-err">已封禁</span>');
  if (u.application_frozen) {
    const src = u.freeze_source === 'admin_manual' ? '手动' : (u.freeze_source === 'auto_stacks' ? '自动' : '');
    out.push(`<span class="badge b-err">已冻结${src ? ' · ' + src : ''}</span>`);
  }
  if (!out.length) out.push('<span class="badge b-ok">开放</span>');
  return out.join(' ');
}
function renderPenalizedTable(list) {
  SEC_PEN.items = new Map();
  const rows = list.map(u => {
    const ref = admRef(u);
    if (ref) SEC_PEN.items.set(ref, u);
    const on = !!ref && SEC_PEN.sel.has(ref);
    const stacks = Number(u.penalty_stacks || 0);
    const strikes = Number(u.code_strike_count || 0);
    const note = admScrubText(u.freeze_reason || u.last_risk_reason || u.last_penalty_reason || '--');
    return `<tr class="sec-row${on ? ' selected' : ''}" data-ref="${escAttr(ref)}" aria-selected="${on}">
      <td class="du-cb-col"><input type="checkbox" class="du-cb sec-row-cb" data-ref="${escAttr(ref)}" aria-label="选择 ${escAttr(admDisplayName(u))}"${on ? ' checked' : ''}${ref ? '' : ' disabled'} /></td>
      <td>${admMemberHtml(u)}</td>
      <td class="tnum nowrap"><span class="badge ${stacks >= 3 ? 'b-err' : (stacks > 0 ? 'b-warn' : 'b-dim')}">${stacks}/${SEC_PEN_CAP} 层</span></td>
      <td class="tnum nowrap"><span class="badge ${strikes >= 3 ? 'b-err' : (strikes > 0 ? 'b-warn' : 'b-dim')}">${strikes}/3</span></td>
      <td class="nowrap">${secPenStateBadges(u)}</td>
      <td class="muted sec-note" title="${escAttr(note)}">${escAttr(note)}</td>
    </tr>`;
  }).join('');
  SEC_PEN.sel.forEach(id => { if (!SEC_PEN.items.has(id)) SEC_PEN.sel.delete(id); });
  document.getElementById('secPenalizedTable').innerHTML =
    '<colgroup><col style="width:46px" /><col style="width:24%" /><col style="width:12%" /><col style="width:11%" /><col style="width:16%" /><col /></colgroup>' +
    '<thead><tr><th class="du-cb-col"><input type="checkbox" id="penSelectAll" class="du-cb" aria-label="全选本页" /></th><th>成员</th><th>DEBUFF</th><th>防码</th><th>申请窗口</th><th>冻结 / 惩罚说明</th></tr></thead><tbody>' +
    (rows || '<tr><td colspan="6" class="muted">当前筛选下无成员</td></tr>') + '</tbody>';
  syncPenaltyActionBar();
}
function syncPenaltyActionBar() {
  const n = SEC_PEN.sel.size;
  document.querySelectorAll('#secPenalizedTable tr.sec-row').forEach(tr => {
    const on = SEC_PEN.sel.has(tr.dataset.ref);
    tr.classList.toggle('selected', on);
    tr.setAttribute('aria-selected', on ? 'true' : 'false');
    const cb = tr.querySelector('.sec-row-cb');
    if (cb) cb.checked = on;
  });
  const all = document.getElementById('penSelectAll');
  if (all) {
    const total = SEC_PEN.items.size;
    all.checked = total > 0 && n === total;
    all.indeterminate = n > 0 && n < total;
  }
  const bar = document.getElementById('auditPenaltyActionBar');
  if (bar) bar.classList.toggle('active', n > 0);
  const txt = document.getElementById('penaltySelText');
  if (txt) {
    txt.classList.toggle('hidden', !n);
    if (n === 1) txt.innerHTML = `已选 <b>${escAttr(admDisplayName(SEC_PEN.items.get([...SEC_PEN.sel][0])))}</b>`;
    else txt.innerHTML = n ? `已选 <b class="tnum">${n}</b> 人` : '';
  }
  const clr = document.getElementById('penClearBtn');
  if (clr) clr.classList.toggle('hidden', !n);
  document.querySelectorAll('#auditPenaltyActionBar [data-pen-act]').forEach(b => {
    const single = b.hasAttribute('data-pen-single');
    b.disabled = SEC_PEN.busy || !n || (single && n !== 1);
  });
}
function penClearSelection() { SEC_PEN.sel.clear(); syncPenaltyActionBar(); }
(function bindPenalizedTable() {
  const tbl = document.getElementById('secPenalizedTable');
  if (tbl) {
    tbl.addEventListener('change', e => {
      const t = e.target;
      if (!t) return;
      if (t.id === 'penSelectAll') {
        if (t.checked) SEC_PEN.items.forEach((_, id) => SEC_PEN.sel.add(id)); else SEC_PEN.sel.clear();
      } else if (t.classList && t.classList.contains('sec-row-cb') && t.dataset.ref) {
        if (t.checked) SEC_PEN.sel.add(t.dataset.ref); else SEC_PEN.sel.delete(t.dataset.ref);
      } else return;
      syncPenaltyActionBar();
    });
    tbl.addEventListener('click', e => {
      const t = e.target;
      if (!t || !t.closest || t.closest('input, button, a, label')) return;
      const tr = t.closest('tr.sec-row');
      if (!tr || !tr.dataset.ref) return;
      const id = tr.dataset.ref;
      if (SEC_PEN.sel.has(id)) SEC_PEN.sel.delete(id); else SEC_PEN.sel.add(id);
      syncPenaltyActionBar();
    });
  }
  const seg = document.getElementById('penFilterSeg');
  if (seg) seg.addEventListener('click', e => {
    const b = e.target && e.target.closest ? e.target.closest('[data-pen-filter]') : null;
    if (!b) return;
    SEC_PEN.filter = b.getAttribute('data-pen-filter') || 'all';
    SEC_PEN.sel.clear();
    loadPenaltiesList(1);
  });
})();
const onPenSearchInput = admDebounce(v => {
  SEC_PEN.q = String(v || '').trim();
  SEC_PEN.sel.clear();
  loadPenaltiesList(1);
}, 300);
async function secPenaltyAct(action) {
  const refs = [...SEC_PEN.sel];
  const n = refs.length;
  if (!n || SEC_PEN.busy || !SEC_PEN_LABELS[action]) return;
  const who = n === 1 ? `「${admDisplayName(SEC_PEN.items.get(refs[0]))}」` : `${n} 位成员`;
  let reason = '';
  if (action === 'add_debuff') {
    const r = await admAskReason({
      title: '批量 +1 层 DEBUFF', text: `将为 ${who} 各叠加 1 层 DEBUFF（封顶 ${SEC_PEN_CAP} 层，写入惩罚事件）。`,
      presets: ['饭票浪费率超标', '水字刷量', '恶意防码试探', '违反群规'], required: true, confirmText: '确认加层', danger: true,
    });
    if (r === null) return;
    reason = r;
  } else if (action === 'freeze_apply' || action === 'ban') {
    const r = await admAskReason({
      title: action === 'ban' ? '封禁成员' : '冻结申请窗口', text: `目标：${who}`,
      presets: action === 'ban' ? ['中转盗刷', '异常脚本', '账号共享', '违反群规'] : ['管理员手动关闭申请窗口', '待核实异常用量'],
      confirmText: action === 'ban' ? '确认封禁' : '确认冻结', danger: true,
    });
    if (r === null) return;
    reason = r;
  } else if ((action === 'clear_debuff' || action === 'unban') && !confirm(`确认对 ${who} 执行「${SEC_PEN_LABELS[action]}」？`)) return;
  SEC_PEN.busy = true;
  syncPenaltyActionBar();
  try {
    let r;
    if (action === 'freeze_apply' || action === 'ban') {
      /* 冻结 / 封禁为单人高危操作，沿用逐人接口（后端兼容 member_ref 解析） */
      r = await admPostJson(`/__zy/admin/model-security/users/${encodeURIComponent(refs[0])}/action`, { action, reason });
    } else {
      const body = { targets: refs, action };
      if (reason) body.reason = reason;
      r = await admPostJson('/__zy/admin/security/penalties/batch', body);
    }
    toast(admBatchSummary(r, n, `已对 ${who} 执行「${SEC_PEN_LABELS[action]}」`));
    SEC_PEN.sel.clear();
    await loadPenaltiesList();
  } catch (e) { toast(e.message); }
  finally { SEC_PEN.busy = false; syncPenaltyActionBar(); }
}

/* ==================== 6.6. 用户审计 · 预设禁入名单（永久数字 ID 前置拒入） ==================== */
/* 条目 id 只留在内存，DOM 仅写行序号；所有后端文本先脱敏再转义 */
const PRE_BL = { items: [], q: '', loaded: false, busy: false, seq: 0 };
function preBlText(v) { return admScrubText(admClean(v)); }
function preBlView(it) {
  const o = it && typeof it === 'object' ? it : {};
  const handle = String(o.handle == null ? '' : o.handle).trim();
  const uname = preBlText(String(o.username_norm == null ? '' : o.username_norm).trim().replace(/^@+/, ''))
    || (handle.startsWith('@') ? preBlText(handle.replace(/^@+/, '')) : '');
  const name = preBlText(o.display_name);
  const ref = preBlText(o.member_ref);
  /* 仅录入永久 ID、尚无用户名的条目以 member_ref 标识（handle 可能直接等于 member_ref），用户名待首次登录尝试时同步 */
  const pending = (!uname && !handle) || (Boolean(ref) && (handle === ref || !uname));
  const label = uname ? '@' + uname : ((pending && ref) || preBlText(handle) || name || ref || '未命名成员');
  const note = pending ? '待首次登录同步用户名' : '';
  return { label, name: name && name !== label && name !== uname ? name : '', ref, note, reason: preBlText(o.reason) };
}
async function loadPreBlacklist() {
  const seq = ++PRE_BL.seq;
  try {
    const r = await api('/__zy/admin/pre-blacklist');
    if (seq !== PRE_BL.seq) return;
    PRE_BL.items = Array.isArray(r && r.items) ? r.items.filter(it => it && typeof it === 'object') : [];
    PRE_BL.loaded = true;
    renderPreBlacklistTable();
  } catch (e) {
    if (seq !== PRE_BL.seq) return;
    if (!PRE_BL.loaded) renderPreBlacklistTable('加载失败，请刷新重试');
    toast(e.message);
  }
}
function onPreBlacklistSearch(val) {
  PRE_BL.q = String(val || '').trim().toLowerCase();
  if (PRE_BL.loaded) renderPreBlacklistTable();
}
function renderPreBlacklistTable(emptyMsg) {
  const badge = document.getElementById('preBlacklistCountBadge');
  if (badge) badge.textContent = `${PRE_BL.items.length} 条`;
  const body = document.querySelector('#preBlacklistTable tbody');
  if (!body) return;
  const rows = PRE_BL.items.map((it, idx) => {
    const v = preBlView(it);
    if (PRE_BL.q && ![v.label, v.name, v.ref, v.reason].some(s => s.toLowerCase().includes(PRE_BL.q))) return '';
    const lockHtml = `<span class="badge b-ok">已锁定永久 ID</span>${v.ref && v.ref !== v.label ? `<div class="muted mono pre-bl-sub">${escAttr(v.ref)}</div>` : ''}`;
    const lockTitle = Number(it.locked_at) ? ` title="${escAttr('锁定于 ' + fmtBjtTs(it.locked_at))}"` : '';
    const hits = Math.max(0, Math.floor(Number(it.hit_count) || 0));
    const lastHit = Number(it.last_hit_at) ? fmtBjtTs(it.last_hit_at) : '尚未触发';
    return `<tr>
      <td class="pre-bl-target"><span class="mono">${escAttr(v.label)}</span>${v.name ? `<div class="muted pre-bl-sub">${escAttr(v.name)}</div>` : ''}${v.note ? `<div class="muted pre-bl-sub">${escAttr(v.note)}</div>` : ''}</td>
      <td class="nowrap"${lockTitle}>${lockHtml}</td>
      <td class="muted pre-bl-reason">${escAttr(v.reason || '--')}</td>
      <td class="tnum nowrap">${hits} 次<div class="muted pre-bl-sub">${escAttr(lastHit)}</div></td>
      <td class="muted tnum nowrap">${escAttr(fmtBjtTs(it.created_at))}</td>
      <td class="nowrap"><button type="button" class="btn btn-red btn-sm" data-pre-bl-remove="${idx}" aria-label="${escAttr('移除 ' + v.label)}"${PRE_BL.busy ? ' disabled' : ''}>移除</button></td>
    </tr>`;
  }).join('');
  body.innerHTML = rows || `<tr><td colspan="6" class="muted">${escAttr(emptyMsg || (PRE_BL.items.length ? '没有匹配的禁入条目' : '暂无预设禁入条目'))}</td></tr>`;
}
function preBlSetBusy(on) {
  PRE_BL.busy = on;
  document.querySelectorAll('#preBlacklistSubmitBtn, #preBlacklistTable [data-pre-bl-remove]').forEach(b => { b.disabled = on; });
}
async function submitPreBlacklist() {
  if (PRE_BL.busy) return;
  const targetsEl = document.getElementById('preBlacklistTargetsInput');
  const reasonEl = document.getElementById('preBlacklistReasonInput');
  if (!targetsEl) return;
  /* 逗号 / 空格 / 换行统一归一为换行分隔 */
  const tokens = targetsEl.value.split(/[\s,，]+/).filter(Boolean);
  if (!tokens.length) { toast('请输入 Discord 永久数字用户 ID 或站内成员 @username'); targetsEl.focus(); return; }
  /* 仅接受：数字 Discord ID / 站内成员 @username / 成员引用 m_xxxxxxxxxxxx */
  const t = tokens.find(x => !/^\d{15,22}$/.test(x) && !/^@[a-zA-Z0-9._]{2,32}$/.test(x) && !/^m_[0-9a-f]{12}$/.test(x));
  if (t !== undefined) {
    toast(`「${admScrubText(t.length > 24 ? t.slice(0, 24) + '...' : t)}」须为 15~22 位纯数字 Discord ID 或 @username`);
    targetsEl.focus();
    return;
  }
  const targets = tokens.join('\n');
  const reason = reasonEl ? reasonEl.value.trim() : '';
  /* 请求发出前立即清空，避免原始数字 ID 在等待期间或请求被拒后滞留页面 */
  targetsEl.value = '';
  if (reasonEl) reasonEl.value = '';
  preBlSetBusy(true);
  try {
    const r = await admPostJson('/__zy/admin/pre-blacklist', { targets, reason });
    toast(admScrubText((r && typeof r.message === 'string' && r.message.trim()) || '已添加至预设禁入名单'));
    await loadPreBlacklist();
  } catch (e) { toast(admScrubText(e.message)); }
  finally { preBlSetBusy(false); }
}
async function removePreBlacklist(entryId) {
  const id = String(entryId == null ? '' : entryId);
  if (!id || PRE_BL.busy) return;
  const it = PRE_BL.items.find(x => String(x.id || x.entry_uid || '') === id);
  if (!confirm(`确认将「${it ? preBlView(it).label : '该条目'}」移出预设禁入名单？`)) return;
  preBlSetBusy(true);
  try {
    const r = await api(`/__zy/admin/pre-blacklist/${encodeURIComponent(id)}`, { method: 'DELETE' });
    toast(admScrubText((r && typeof r.message === 'string' && r.message.trim()) || '已移出预设禁入名单'));
    await loadPreBlacklist();
  } catch (e) { toast(admScrubText(e.message)); }
  finally { preBlSetBusy(false); }
}
(function bindPreBlacklistTable() {
  const tbl = document.getElementById('preBlacklistTable');
  if (tbl) tbl.addEventListener('click', e => {
    const b = e.target && e.target.closest ? e.target.closest('[data-pre-bl-remove]') : null;
    if (!b || b.disabled) return;
    const it = PRE_BL.items[Number(b.getAttribute('data-pre-bl-remove'))];
    if (it) removePreBlacklist(it.id || it.entry_uid);
  });
})();

/* ==================== 6. 调用日志：今日 + 近 7 天折叠历史 + 底部筛选栏 ==================== */
const LOGS_STATE = { model: '', status: 'all', member: '', todayDate: '', openDays: new Set(), dayCache: new Map(), dayLoading: new Set(), memberTimer: null, seq: 0, groups: [] };
const LOGS_DAY_LIMIT = 200;
const LOGS_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
function logsFilterQs(extra) {
  const qs = new URLSearchParams();
  if (LOGS_STATE.model) qs.set('model', LOGS_STATE.model);
  qs.set('status', LOGS_STATE.status || 'all');
  if (LOGS_STATE.member) qs.set('member', LOGS_STATE.member);
  Object.entries(extra || {}).forEach(([k, v]) => qs.set(k, String(v)));
  return qs.toString();
}
function logsReadFilters() {
  const m = document.getElementById('logsFilterModel');
  const s = document.getElementById('logsFilterStatus');
  const q = document.getElementById('logsFilterMember');
  const next = {
    model: m ? String(m.value || '').trim() : '',
    status: s ? (String(s.value || 'all').trim() || 'all') : 'all',
    member: q ? String(q.value || '').trim() : '',
  };
  const changed = next.model !== LOGS_STATE.model || next.status !== LOGS_STATE.status || next.member !== LOGS_STATE.member;
  Object.assign(LOGS_STATE, next);
  if (changed) {
    LOGS_STATE.openDays.clear();
    LOGS_STATE.dayCache.clear();
  }
  return changed;
}
function logsIsOk(code) { const c = Number(code); return c >= 200 && c < 400; }
function logsSafeAvatar(url) { return admSafeAvatar(url); }
function logsMemberCell(l) {
  /* 兜底链禁止回退到 l.discord_id；所有候选再过一遍纯数字 ID 清洗 */
  const name = admClean(l.display_name) || admClean(l.global_name) || admClean(l.username) || admClean(l.key_name) || '--';
  return admMemberHtml(l, name, 'logs-member');
}
function renderLogsTableHtml(items, emptyMsg) {
  const rows = (Array.isArray(items) ? items : []).map(l => {
    const ok = logsIsOk(l.status_code);
    const err = !ok && l.error_message ? ` title="${escAttr(admScrubText(l.error_message))}"` : '';
    let costHtml = '<span class="muted">--</span>';
    if (l.ticket_cost != null) {
      const tc = Number(l.ticket_cost) || 0;
      const estIn = Number(l.est_input_tokens) || 0;
      const totTk = Number(l.total_tokens) || 0;
      const tips = [`实际核销 ${tc} 票`];
      if (totTk > 0) tips.push(`真实总量 ${totTk.toLocaleString()} Tokens`);
      if (estIn > 0) tips.push(`估算输入 ${estIn.toLocaleString()} Tokens`);
      costHtml = `<span class="badge ${tc > 0 ? 'b-primary' : 'b-dim'} tnum" title="${escAttr(tips.join(' · '))}">${tc} 票</span>`;
    }
    return `<tr>
      <td class="tc muted nowrap tnum">${escAttr(fmtBjtTs(l.ts))}</td>
      <td class="tc">${logsMemberCell(l)}</td>
      <td class="tc nowrap"><span class="mono">${escAttr(admScrubText(l.model || l.bucket_id || '--'))}</span></td>
      <td class="tc nowrap"><span class="badge ${ok ? 'b-ok' : 'b-err'}"${err}>${escAttr(l.status_code)}</span></td>
      <td class="tc nowrap">${costHtml}</td>
      <td class="tc nowrap tnum">${Math.round(Number(l.duration_ms) || 0)} ms</td>
      <td class="tc nowrap tnum">${Number(l.total_tokens) || 0}</td>
    </tr>`;
  }).join('');
  return '<colgroup><col style="width:16%" /><col style="width:18%" /><col /><col style="width:9%" /><col style="width:9%" /><col style="width:11%" /><col style="width:11%" /></colgroup>' +
    '<thead><tr><th class="tc">时间</th><th class="tc">成员</th><th class="tc">模型</th><th class="tc">状态</th><th class="tc">核销</th><th class="tc">耗时</th><th class="tc">Tokens</th></tr></thead><tbody>' +
    (rows || `<tr><td colspan="7" class="muted tc">${escAttr(emptyMsg || '暂无调用记录')}</td></tr>`) + '</tbody>';
}
function logsSyncFilterSummary() {
  const el = document.getElementById('logsFilterSummary');
  if (!el) return;
  const parts = [];
  if (LOGS_STATE.model) parts.push(LOGS_STATE.model);
  if (LOGS_STATE.status === 'ok') parts.push('仅成功');
  else if (LOGS_STATE.status === 'err') parts.push('仅异常');
  if (LOGS_STATE.member) parts.push(`成员「${admScrubText(LOGS_STATE.member)}」`);
  el.textContent = parts.length ? `筛选：${parts.join(' · ')}` : '未筛选';
}
function logsHistoryGroups() {
  const todayDate = LOGS_STATE.todayDate;
  return (LOGS_STATE.groups || []).filter(g => g && LOGS_DATE_RE.test(String(g.pt_date || '')) && g.pt_date !== todayDate).slice(0, 7);
}
function logsDayBodyHtml(day) {
  if (LOGS_STATE.dayLoading.has(day)) return '<div class="muted tc logs-acc-loading">加载中...</div>';
  const items = LOGS_STATE.dayCache.get(day);
  if (!items) return '<div class="muted tc logs-acc-loading">加载中...</div>';
  const note = items.length >= LOGS_DAY_LIMIT ? `<div class="muted tc" style="font-size:0.74rem;margin-top:6px;">仅显示当日最新 ${LOGS_DAY_LIMIT} 条</div>` : '';
  return `<div class="logs-acc-scroll"><table>${renderLogsTableHtml(items, '当日暂无匹配记录')}</table></div>${note}`;
}
function renderLogsHistory() {
  const box = document.getElementById('logsHistoryAccordion');
  if (!box) return;
  const groups = logsHistoryGroups();
  const meta = document.getElementById('logsHistoryMeta');
  if (meta) meta.textContent = groups.length ? `${groups.length} 天有记录 · 默认折叠 · 点击日期按需加载` : '默认折叠 · 点击日期按需加载';
  [...LOGS_STATE.openDays].forEach(d => { if (!groups.some(g => g.pt_date === d)) LOGS_STATE.openDays.delete(d); });
  box.innerHTML = groups.length ? groups.map(g => {
    const day = String(g.pt_date);
    const open = LOGS_STATE.openDays.has(day);
    return `<div class="logs-acc-item${open ? ' open' : ''}" data-day="${day}">
      <div class="logs-acc-head" role="button" tabindex="0" aria-expanded="${open}" onclick="toggleLogHistoryDay('${day}')" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();toggleLogHistoryDay('${day}');}">
        <svg class="ico logs-acc-chev" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>
        <b class="mono tnum">${day}</b>
        <span class="muted tnum">共 ${Number(g.total) || 0} 条（成功 ${Number(g.ok) || 0} / 异常 ${Number(g.err) || 0}）</span>
        <span class="lot-gap" style="flex:1;"></span>
        <button type="button" class="btn btn-ghost btn-sm logs-acc-del" onclick="event.stopPropagation(); deleteLogsByDate('${day}')" onkeydown="event.stopPropagation()">删除</button>
      </div>
      <div class="logs-acc-body"${open ? '' : ' hidden'}>${open ? logsDayBodyHtml(day) : ''}</div>
    </div>`;
  }).join('') : '<div class="muted tc" style="padding:10px 0;">近 7 天暂无历史调用记录</div>';
}
function renderLogsDayBody(day) {
  const item = [...document.querySelectorAll('#logsHistoryAccordion .logs-acc-item')].find(el => el.dataset.day === day);
  if (!item) return;
  const open = LOGS_STATE.openDays.has(day);
  item.classList.toggle('open', open);
  const head = item.querySelector('.logs-acc-head');
  if (head) head.setAttribute('aria-expanded', open ? 'true' : 'false');
  const body = item.querySelector('.logs-acc-body');
  if (!body) return;
  body.hidden = !open;
  body.innerHTML = open ? logsDayBodyHtml(day) : '';
}
async function loadLogsDay(day) {
  if (!LOGS_DATE_RE.test(String(day || '')) || LOGS_STATE.dayLoading.has(day)) return;
  const seq = LOGS_STATE.seq;
  LOGS_STATE.dayLoading.add(day);
  renderLogsDayBody(day);
  try {
    const d = await api(`/__zy/admin/logs?${logsFilterQs({ pt_date: day, limit: LOGS_DAY_LIMIT })}`);
    if (seq !== LOGS_STATE.seq) return;
    LOGS_STATE.dayCache.set(day, Array.isArray(d && d.items) ? d.items : []);
  } catch (e) {
    if (seq === LOGS_STATE.seq) { LOGS_STATE.openDays.delete(day); toast(e.message); }
  } finally {
    LOGS_STATE.dayLoading.delete(day);
    if (seq === LOGS_STATE.seq) renderLogsDayBody(day);
  }
}
function toggleLogHistoryDay(date) {
  const day = String(date || '');
  if (!LOGS_DATE_RE.test(day)) return;
  if (LOGS_STATE.openDays.has(day)) LOGS_STATE.openDays.delete(day);
  else LOGS_STATE.openDays.add(day);
  renderLogsDayBody(day);
  if (LOGS_STATE.openDays.has(day) && !LOGS_STATE.dayCache.has(day)) loadLogsDay(day);
}
async function loadLogsTab() {
  logsReadFilters();
  logsSyncFilterSummary();
  const seq = ++LOGS_STATE.seq;
  LOGS_STATE.dayLoading.clear();
  try {
    /* 先取服务端 today_date + daily_groups，再严格按 pt_date=today 拉取今日日志，避免混入历史记录 */
    const head = await api(`/__zy/admin/logs?${logsFilterQs({ limit: 1 })}`);
    if (seq !== LOGS_STATE.seq) return;
    const today = String((head && head.today_date) || '');
    LOGS_STATE.todayDate = LOGS_DATE_RE.test(today) ? today : '';
    LOGS_STATE.groups = Array.isArray(head && head.daily_groups) ? head.daily_groups : [];
    let items = [];
    if (LOGS_STATE.todayDate) {
      const d = await api(`/__zy/admin/logs?${logsFilterQs({ pt_date: LOGS_STATE.todayDate, limit: LOGS_DAY_LIMIT })}`);
      if (seq !== LOGS_STATE.seq) return;
      items = Array.isArray(d && d.items) ? d.items : [];
    }
    const tbl = document.getElementById('logsTable');
    if (tbl) tbl.innerHTML = renderLogsTableHtml(items, '今日暂无调用记录');
    const g = LOGS_STATE.groups.find(x => x && x.pt_date === LOGS_STATE.todayDate);
    const meta = document.getElementById('logsTodayMeta');
    if (meta) {
      const total = g ? Number(g.total) || 0 : items.length;
      meta.textContent = LOGS_STATE.todayDate
        ? `${LOGS_STATE.todayDate} · ${total} 条${total > items.length ? ` · 显示最新 ${items.length}` : ''}`
        : '--';
    }
    const clr = document.getElementById('logsClearTodayBtn');
    if (clr) clr.disabled = !LOGS_STATE.todayDate;
    /* 刷新时丢弃旧缓存，已展开的日期重新按当前筛选拉取 */
    LOGS_STATE.dayCache.clear();
    renderLogsHistory();
    [...LOGS_STATE.openDays].forEach(day => loadLogsDay(day));
  } catch (e) { if (seq === LOGS_STATE.seq) toast(e.message); }
}
function onLogsFilterChange() {
  clearTimeout(LOGS_STATE.memberTimer);
  loadLogsTab();
}
function onLogsMemberInput(v) {
  clearTimeout(LOGS_STATE.memberTimer);
  LOGS_STATE.memberTimer = setTimeout(() => { loadLogsTab(); }, 300);
}
async function deleteLogsByDate(ptDate) {
  const day = String(ptDate || '').trim();
  if (!LOGS_DATE_RE.test(day)) { toast('暂无可删除的日期'); return; }
  const isToday = day === LOGS_STATE.todayDate;
  if (!confirm(`确认删除 ${day}${isToday ? '（今日）' : ''} 的全部调用日志？该操作不可恢复，且不受当前筛选条件限制。`)) return;
  try {
    const r = await api(`/__zy/admin/logs?pt_date=${encodeURIComponent(day)}`, { method: 'DELETE' });
    toast(`已删除 ${day} 日志 ${Number(r && r.deleted) || 0} 条`);
    LOGS_STATE.openDays.delete(day);
    LOGS_STATE.dayCache.clear();
    await loadLogsTab();
  } catch (e) { toast(e.message); }
}
async function clearAllLogs() {
  if (!confirm('确认清空全部调用日志？所有日期的记录将被永久删除，且不受当前筛选条件限制。')) return;
  try {
    const r = await api('/__zy/admin/logs/clear?all=true', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}'
    });
    toast(`已清空全部日志（${Number(r && r.deleted) || 0} 条）`);
    LOGS_STATE.openDays.clear();
    LOGS_STATE.dayCache.clear();
    await loadLogsTab();
  } catch (e) { toast(e.message); }
}

/* ==================== 4. 站点设置：标语 + 闭站 + 图文情绪公告编辑器 ==================== */
const DEFAULT_MAINT_MSG = '雲猫小锅饭当前处于技术性闭站维护与号池调优中，期间暂停摇号与社区调用（已中签未用额度自动豁免违规审计），整备完成后重新开锅！';
/* site_announcement 已由图文公告编辑器接管；循环只读取页面上存在的元素 */
const SETTINGS_KEYS = [
  'site_title', 'public_base_url', 'discord_client_id', 'discord_allowed_guild_ids',
  'discord_guild_name', 'discord_redirect_uri',
  'global_save_payload', 'gate_subtitle', 'gate_login_btn_text', 'gate_foot_hint', 'gate_rules_json',
  'site_maintenance_closed', 'site_maintenance_message',
];
const DEFAULT_GATE_RULES = [
  { icon: 'shield', text: '仅限 {guild_name} 社区成员进入', enabled: true },
  { icon: 'lock', text: '请妥善保管个人密钥，不要分享给他人', enabled: true },
  { icon: 'clock', text: '每 {cycle_days} 天需重新验证一次成员身份', enabled: true },
];
const GATE_RULE_ICONS = { shield: '盾牌', lock: '锁', clock: '时钟', spark: '闪光' };
const GATE_RULE_MAX = 6;
const gateRulesList = document.getElementById('gateRulesEditorList');
const gateRuleAdd = document.getElementById('gateRuleAddBtn');
function syncGateRuleCount() {
  const count = gateRulesList.childElementCount;
  document.getElementById('gateRuleCountLbl').textContent = `${count} / ${GATE_RULE_MAX} 条`;
  gateRuleAdd.disabled = count >= GATE_RULE_MAX;
  Array.from(gateRulesList.children).forEach((row, i) => {
    row.querySelector('.ann-item-no').textContent = '#' + (i + 1);
    row.setAttribute('aria-label', `第 ${i + 1} 条登录页规则`);
  });
}
function appendGateRule(rule) {
  if (gateRulesList.childElementCount >= GATE_RULE_MAX) return;
  const row = document.createElement('div');
  row.className = 'ann-item';
  row.setAttribute('role', 'group');
  row.innerHTML = `<div class="ann-item-head">
    <span class="ann-item-no tnum"></span>
    <button type="button" role="switch" class="g-switch" aria-label="启用规则"></button>
    <span class="muted ann-item-state"></span>
    <select aria-label="规则图标" style="width:auto;flex:1;min-width:5em;">
      ${Object.entries(GATE_RULE_ICONS).map(([key, name]) => `<option value="${key}">${name}</option>`).join('')}
    </select>
    <button type="button" class="btn btn-ghost btn-sm" data-gate-remove>删除</button>
  </div>
  <textarea class="ann-text" rows="2" maxlength="80" required placeholder="规则文案（1 至 80 字）" aria-label="规则文案"></textarea>`;
  const toggle = row.querySelector('[role="switch"]');
  const text = row.querySelector('textarea');
  row.querySelector('select').value = rule.icon;
  text.value = rule.text;
  function setEnabled(enabled) {
    toggle.setAttribute('aria-checked', String(enabled));
    row.classList.toggle('is-off', !enabled);
    row.querySelector('.ann-item-state').textContent = enabled ? '启用' : '停用';
  }
  setEnabled(rule.enabled);
  toggle.onclick = () => setEnabled(toggle.getAttribute('aria-checked') !== 'true');
  row.querySelector('[data-gate-remove]').onclick = () => {
    row.remove();
    syncGateRuleCount();
  };
  gateRulesList.appendChild(row);
  syncGateRuleCount();
  return text;
}
function renderGateRules(raw) {
  const rules = typeof raw === 'string' ? JSON.parse(raw) : (raw ?? DEFAULT_GATE_RULES);
  if (!Array.isArray(rules) || rules.length > GATE_RULE_MAX ||
      rules.some(r => !r || typeof r.text !== 'string' || typeof r.enabled !== 'boolean' ||
        !Object.hasOwn(GATE_RULE_ICONS, r.icon))) {
    throw new Error('登录页规则格式无效');
  }
  gateRulesList.replaceChildren();
  rules.forEach(appendGateRule);
  syncGateRuleCount();
}
gateRuleAdd.onclick = () => appendGateRule({ icon: 'shield', text: '', enabled: true })?.focus();
document.getElementById('gateRuleResetBtn').onclick = () => renderGateRules(DEFAULT_GATE_RULES);
function readGateRules() {
  return Array.from(gateRulesList.children, (row, i) => {
    const text = row.querySelector('textarea');
    const icon = row.querySelector('select').value;
    if (!Object.hasOwn(GATE_RULE_ICONS, icon)) throw new Error(`请选择第 ${i + 1} 条规则的图标`);
    if (!text.value.trim() || Array.from(text.value).length > 80) {
      text.focus();
      throw new Error(`第 ${i + 1} 条登录页规则须为 1 至 80 字`);
    }
    return { icon, text: text.value.trim(), enabled: row.querySelector('[role="switch"]').getAttribute('aria-checked') === 'true' };
  });
}

const ANN_MAX_ITEMS = 12;
const ANN_MAX_TEXT = 500;
const ANN_MAX_TAGLINE = 120;
const ANN_MAX_WEBP_BYTES = 65536;
const ANN_WEBP_PREFIX = 'data:image/webp;base64,';
const ANN_IMG_EDGES = [360, 260, 180];
const ANN_IMG_QUALITIES = [0.82, 0.72, 0.62, 0.50];
function annSvg(paths) { return `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true">${paths}</svg>`; }
/* 单色线性情绪图标：mood_value 只保存纯字母 key */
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
/* 猫猫纯文本颜文字：不含尖括号、不含彩色 Emoji */
const ANN_KAOMOJIS = ['(=^･ω･^=)', '(=^･ｪ･^=)', '(^･o･^)ﾉ"', '(=‐ω‐=)', '(^._.^)ﾉ', '(=^‥^=)', '(=ＴェＴ=)', 'ฅ^•ﻌ•^ฅ'];
const ANN_MOODS = [['none', '无'], ['svg', '图标'], ['kaomoji', '颜文字']];
let ANN_ITEMS = [];
let ANN_LEGACY_SEEDED = false;
let ANN_PICK_IDX = -1;
let SETTINGS_LOADED = false;
let SETTINGS_LOAD_SEQ = 0;
/* 自动持久化：单飞锁 + 合并重放；ANN_EDIT_VER 为本地编辑版本戳，用于判断请求在途期间是否有新改动 */
const ANN_PERSIST = { busy: false, pending: null, waiters: [] };
let ANN_EDIT_VER = 0;
function annHasIcon(key) { return Object.prototype.hasOwnProperty.call(ANN_SVG_ICONS, key); }
function annMoodSvgHtml(key) { return ANN_SVG_ICONS[annHasIcon(key) ? key : 'sparkle'].svg; }
function annNormItem(raw) {
  const r = raw && typeof raw === 'object' ? raw : {};
  const mood = ['none', 'svg', 'kaomoji'].includes(r.mood_type) ? r.mood_type : 'none';
  let value = String(r.mood_value || '');
  if (mood === 'svg' && !annHasIcon(value)) value = 'sparkle';
  if (mood === 'kaomoji' && (!value || /[<>]/.test(value))) value = ANN_KAOMOJIS[0];
  return {
    id: String(r.id || ''),
    text: String(r.text || '').slice(0, ANN_MAX_TEXT),
    mood_type: mood,
    mood_value: mood === 'none' ? '' : value,
    image_webp: annValidWebp(r.image_webp) ? String(r.image_webp) : '',
    enabled: r.enabled !== false,
  };
}
/* 严格校验 WebP data URL：前缀 + Base64 格式 + atob 解码 + 12..64KB + RIFF....WEBP 头；合法返回精确字节数，否则 0 */
function annValidWebp(dataUrl) {
  if (typeof dataUrl !== 'string' || !dataUrl.startsWith(ANN_WEBP_PREFIX)) return 0;
  const b64 = dataUrl.slice(ANN_WEBP_PREFIX.length);
  if (!b64 || b64.length % 4 !== 0 || !/^[A-Za-z0-9+/]+={0,2}$/.test(b64)) return 0;
  let bin;
  try { bin = atob(b64); } catch (e) { return 0; }
  const bytes = bin.length;
  if (bytes < 12 || bytes > ANN_MAX_WEBP_BYTES) return 0;
  if (bin.slice(0, 4) !== 'RIFF' || bin.slice(8, 12) !== 'WEBP') return 0;
  return bytes;
}
function annFmtKb(bytes) { return (Math.max(0, Number(bytes) || 0) / 1024).toFixed(1) + ' KB'; }
function annMoodPickerHtml(it, i) {
  if (it.mood_type === 'svg') {
    return `<div class="ann-mood-picker ann-mood-svg-grid" role="group" aria-label="选择情绪图标">${Object.keys(ANN_SVG_ICONS).map(k =>
      `<button type="button" class="ann-mood-opt${it.mood_value === k ? ' active' : ''}" data-ann-act="svg" data-ann-idx="${i}" data-ann-val="${k}" title="${escAttr(ANN_SVG_ICONS[k].label)}" aria-label="${escAttr(ANN_SVG_ICONS[k].label)}" aria-pressed="${it.mood_value === k}">${ANN_SVG_ICONS[k].svg}</button>`
    ).join('')}</div>`;
  }
  if (it.mood_type === 'kaomoji') {
    return `<div class="ann-mood-picker" role="group" aria-label="选择颜文字">${ANN_KAOMOJIS.map((k, j) =>
      `<button type="button" class="ann-mood-opt ann-kaomoji${it.mood_value === k ? ' active' : ''}" data-ann-act="kaomoji" data-ann-idx="${i}" data-ann-val="${j}" aria-pressed="${it.mood_value === k}">${escAttr(k)}</button>`
    ).join('')}</div>`;
  }
  return '';
}
function annImageHtml(it, i) {
  const imgBytes = annValidWebp(it.image_webp);
  if (imgBytes) {
    return `<div class="ann-image has-img">
      <img class="ann-img-preview" src="${escAttr(it.image_webp)}" alt="公告配图预览" />
      <span class="muted tnum ann-img-size">WebP · ${annFmtKb(imgBytes)}</span>
      <button type="button" class="btn btn-ghost btn-sm" data-ann-act="pick-img" data-ann-idx="${i}">更换</button>
      <button type="button" class="btn btn-ghost btn-sm" data-ann-act="clear-img" data-ann-idx="${i}">移除配图</button>
    </div>`;
  }
  return `<div class="ann-image">
    <button type="button" class="btn btn-ghost btn-sm" data-ann-act="pick-img" data-ann-idx="${i}">选择配图</button>
    <span class="muted ann-img-size">自动压缩为 WebP（不超过 64 KB）</span>
  </div>`;
}
function annItemHtml(it, i) {
  return `<div class="ann-item${it.enabled ? '' : ' is-off'}" data-ann-idx="${i}">
    <div class="ann-item-head">
      <span class="ann-item-no tnum">#${i + 1}</span>
      <button type="button" role="switch" class="g-switch" aria-checked="${it.enabled}" aria-label="启用第 ${i + 1} 条公告" data-ann-act="toggle" data-ann-idx="${i}"></button>
      <span class="muted ann-item-state">${it.enabled ? '启用' : '停用'}</span>
      <span class="lot-gap" style="flex:1;"></span>
      <button type="button" class="btn btn-ghost btn-sm" data-ann-act="remove" data-ann-idx="${i}">删除</button>
    </div>
    <textarea class="ann-text" rows="2" maxlength="${ANN_MAX_TEXT}" style="text-align:center;" placeholder="公告正文（最多 ${ANN_MAX_TEXT} 字，可仅放配图）" data-ann-text="${i}" aria-label="第 ${i + 1} 条公告正文">${escAttr(it.text)}</textarea>
    <div class="muted tnum ann-text-count" style="font-size:0.72rem;text-align:center;">${it.text.length} / ${ANN_MAX_TEXT}</div>
    <div class="ann-mood">
      <div class="seg-ctrl ann-mood-seg" role="group" aria-label="情绪点缀">${ANN_MOODS.map(([k, l]) =>
        `<button type="button" class="${it.mood_type === k ? 'active' : ''}" data-ann-act="mood" data-ann-idx="${i}" data-ann-val="${k}" aria-pressed="${it.mood_type === k}">${l}</button>`
      ).join('')}</div>
      ${annMoodPickerHtml(it, i)}
    </div>
    ${annImageHtml(it, i)}
  </div>`;
}
function renderAnnouncementsEditor() {
  const box = document.getElementById('annEditorList');
  if (box) {
    box.innerHTML = ANN_ITEMS.length
      ? ANN_ITEMS.map(annItemHtml).join('')
      : '<div class="muted tc ann-empty" style="padding:10px 0;">暂无公告，点击右上角新增（门户将不展示公告）</div>';
  }
  const lbl = document.getElementById('annCountLbl');
  if (lbl) lbl.textContent = `${ANN_ITEMS.length} / ${ANN_MAX_ITEMS} 条（启用 ${ANN_ITEMS.filter(x => x.enabled).length} 条随机推送）`;
  const add = document.getElementById('annAddBtn');
  if (add) add.disabled = ANN_ITEMS.length >= ANN_MAX_ITEMS;
}
function annRenderKeepFocus() {
  const ae = document.activeElement;
  const idx = ae && ae.hasAttribute && ae.hasAttribute('data-ann-text') ? ae.getAttribute('data-ann-text') : null;
  const sel = idx != null ? [ae.selectionStart, ae.selectionEnd] : null;
  renderAnnouncementsEditor();
  if (idx == null) return;
  const ta = document.querySelector(`#annEditorList [data-ann-text="${idx}"]`);
  if (!ta) return;
  ta.focus();
  try { ta.setSelectionRange(sel[0], sel[1]); } catch (e) {}
}
async function annPersistOnce(toastMsg) {
  const tag = document.getElementById('set_site_tagline');
  const site_tagline = String((tag && tag.value) || '').trim();
  if (site_tagline.length > ANN_MAX_TAGLINE) { toast(`标语最多 ${ANN_MAX_TAGLINE} 字，公告未自动保存`); return false; }
  /* 纯空草稿仅保留在本地，不提交、不阻断其他公告（尤其是刚选好的配图）落库 */
  const valid = [];
  for (let i = 0; i < ANN_ITEMS.length; i++) {
    const it = ANN_ITEMS[i];
    if (!it) continue;
    const text = String(it.text || '').trim();
    if (!text && !it.image_webp) continue;
    if (text.length > ANN_MAX_TEXT) { toast(`第 ${i + 1} 条公告文字超过 ${ANN_MAX_TEXT} 字，公告未自动保存`); return false; }
    if (it.image_webp && !annValidWebp(it.image_webp)) { toast(`第 ${i + 1} 条公告配图不是有效的 WebP（或超过 64 KB），公告未自动保存`); return false; }
    valid.push({ src: it, data: annNormItem(Object.assign({}, it, { text })) });
  }
  const ver = ANN_EDIT_VER;
  try {
    const r = await api('/__zy/admin/announcements', {
      method: 'PUT', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ site_tagline, announcements: valid.map(v => v.data) })
    });
    if (r && r.ok === false) throw new Error(r.error || r.message || '服务器拒绝保存');
    const saved = Array.isArray(r && r.announcements) ? r.announcements : null;
    const fresh = ver === ANN_EDIT_VER;
    valid.forEach((v, j) => {
      const sv = saved && saved.length === valid.length ? annNormItem(saved[j]) : v.data;
      /* 在途期间无新编辑：采用服务端规范化结果；否则仅回填 id，保留用户最新输入（随后由重放提交） */
      if (fresh) Object.assign(v.src, sv);
      else if (!v.src.id && sv.id) v.src.id = sv.id;
    });
    if (fresh && tag && document.activeElement !== tag) tag.value = r && typeof r.site_tagline === 'string' ? r.site_tagline : site_tagline;
    ANN_LEGACY_SEEDED = false;
    annRenderKeepFocus();
    if (toastMsg && !ANN_PERSIST.pending) toast(toastMsg);
    return true;
  } catch (err) {
    toast('公告自动保存失败: ' + err.message);
    return false;
  }
}
async function persistAnnouncementsNow(toastMsg, opts) {
  if (!SETTINGS_LOADED) return false;
  ANN_EDIT_VER++;
  if (ANN_PERSIST.busy) {
    /* 保存中又有新操作：合并为一次待重放任务，完成后按最新本地状态再提交 */
    const prev = ANN_PERSIST.pending;
    ANN_PERSIST.pending = { toastMsg: toastMsg || (prev && prev.toastMsg) || '', opts: opts || (prev && prev.opts) || null };
    return new Promise(resolve => ANN_PERSIST.waiters.push(resolve));
  }
  ANN_PERSIST.busy = true;
  let job = { toastMsg: toastMsg || '', opts: opts || null };
  let ok = false;
  try {
    while (job) {
      ok = await annPersistOnce(job.toastMsg, job.opts);
      job = ANN_PERSIST.pending;
      ANN_PERSIST.pending = null;
    }
  } finally {
    ANN_PERSIST.busy = false;
    const waiters = ANN_PERSIST.waiters.splice(0);
    waiters.forEach(fn => fn(ok));
  }
  return ok;
}
function addAnnouncementItem() {
  if (ANN_ITEMS.length >= ANN_MAX_ITEMS) { toast(`公告最多 ${ANN_MAX_ITEMS} 条`); return; }
  ANN_EDIT_VER++;
  ANN_ITEMS.push(annNormItem({ enabled: true, mood_type: 'none' }));
  renderAnnouncementsEditor();
  const ta = document.querySelector(`#annEditorList [data-ann-text="${ANN_ITEMS.length - 1}"]`);
  if (ta) ta.focus();
}
function annLoadImage(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => { URL.revokeObjectURL(url); resolve(img); };
    img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('图片无法读取')); };
    img.src = url;
  });
}
async function annCompressToWebp(file) {
  if (!file || !/^image\//.test(file.type || '')) throw new Error('请选择图片文件');
  const img = await annLoadImage(file);
  const w0 = img.naturalWidth || img.width;
  const h0 = img.naturalHeight || img.height;
  if (!w0 || !h0) throw new Error('图片尺寸无效');
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('浏览器不支持 Canvas 压缩');
  for (const edge of ANN_IMG_EDGES) {
    const scale = Math.min(1, edge / Math.max(w0, h0));
    canvas.width = Math.max(1, Math.round(w0 * scale));
    canvas.height = Math.max(1, Math.round(h0 * scale));
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    for (const q of ANN_IMG_QUALITIES) {
      const url = canvas.toDataURL('image/webp', q);
      if (!url.startsWith(ANN_WEBP_PREFIX)) throw new Error('当前浏览器不支持导出 WebP，请更换 Chrome / Edge / Firefox');
      const bytes = annValidWebp(url);
      if (bytes) return { url, bytes };
    }
  }
  throw new Error('图片压缩后仍超过 64 KB，请换一张更简单的图片');
}
function annFileInput() {
  let inp = document.getElementById('annImageFileInput');
  if (inp) return inp;
  inp = document.createElement('input');
  inp.type = 'file';
  inp.accept = 'image/*';
  inp.id = 'annImageFileInput';
  inp.className = 'hidden';
  inp.setAttribute('aria-hidden', 'true');
  inp.tabIndex = -1;
  inp.addEventListener('change', async () => {
    const idx = ANN_PICK_IDX;
    const file = inp.files && inp.files[0];
    inp.value = '';
    ANN_PICK_IDX = -1;
    if (!file || !ANN_ITEMS[idx]) return;
    const target = ANN_ITEMS[idx];
    try {
      const { url, bytes } = await annCompressToWebp(file);
      if (ANN_ITEMS.indexOf(target) < 0) return;
      target.image_webp = url;
      renderAnnouncementsEditor();
      await persistAnnouncementsNow(`配图已上传并保存（WebP · ${annFmtKb(bytes)}）`);
    } catch (err) { toast(err.message); }
  });
  document.body.appendChild(inp);
  return inp;
}
function pickAnnImage(idx) {
  const i = Number(idx);
  if (!ANN_ITEMS[i]) return;
  ANN_PICK_IDX = i;
  annFileInput().click();
}
(function bindAnnEditor() {
  const box = document.getElementById('annEditorList');
  if (!box) return;
  box.addEventListener('input', e => {
    const t = e.target;
    if (!t || !t.hasAttribute || !t.hasAttribute('data-ann-text')) return;
    const it = ANN_ITEMS[Number(t.getAttribute('data-ann-text'))];
    if (!it) return;
    it.text = String(t.value || '').slice(0, ANN_MAX_TEXT);
    ANN_EDIT_VER++;
    const cnt = t.parentElement && t.parentElement.querySelector('.ann-text-count');
    if (cnt) cnt.textContent = `${it.text.length} / ${ANN_MAX_TEXT}`;
  });
  box.addEventListener('change', e => {
    const t = e.target;
    if (!t || !t.hasAttribute || !t.hasAttribute('data-ann-text')) return;
    const it = ANN_ITEMS[Number(t.getAttribute('data-ann-text'))];
    if (!it) return;
    it.text = String(t.value || '').slice(0, ANN_MAX_TEXT);
    /* 失焦提交：清空已落库公告的文字也需同步（纯空项由 persist 过滤，不提交） */
    persistAnnouncementsNow('公告与标语已自动保存');
  });
  box.addEventListener('click', e => {
    const b = e.target && e.target.closest ? e.target.closest('[data-ann-act]') : null;
    if (!b) return;
    const i = Number(b.getAttribute('data-ann-idx'));
    const it = ANN_ITEMS[i];
    if (!it) return;
    const act = b.getAttribute('data-ann-act');
    const val = b.getAttribute('data-ann-val') || '';
    if (act === 'pick-img') { pickAnnImage(i); return; }
    if (act === 'remove') {
      if ((it.text || it.image_webp) && !confirm(`确认删除第 ${i + 1} 条公告？将立即保存生效。`)) return;
      ANN_ITEMS.splice(i, 1);
    } else if (act === 'toggle') {
      it.enabled = !it.enabled;
    } else if (act === 'mood') {
      if (it.mood_type === val) return;
      it.mood_type = ['none', 'svg', 'kaomoji'].includes(val) ? val : 'none';
      it.mood_value = it.mood_type === 'svg' ? 'sparkle' : (it.mood_type === 'kaomoji' ? ANN_KAOMOJIS[0] : '');
    } else if (act === 'svg') {
      if (annHasIcon(val)) it.mood_value = val;
    } else if (act === 'kaomoji') {
      const k = ANN_KAOMOJIS[Number(val)];
      if (k) it.mood_value = k;
    } else if (act === 'clear-img') {
      it.image_webp = '';
    } else return;
    renderAnnouncementsEditor();
    persistAnnouncementsNow('公告已自动保存');
  });
})();
(function bindTaglineAutoSave() {
  const tag = document.getElementById('set_site_tagline');
  if (!tag) return;
  tag.addEventListener('change', () => { persistAnnouncementsNow('公告与标语已自动保存'); });
})();
function syncMaintSwitchUi() {
  const inp = document.getElementById('set_site_maintenance_closed');
  const sw = document.getElementById('set_site_maintenance_closed_sw');
  const badge = document.getElementById('maintStatusBadge');
  const card = document.getElementById('announcementSettingCard') || document.getElementById('maintSettingCard');
  const closed = inp && String(inp.value) === '1';
  if (sw) sw.setAttribute('aria-checked', closed ? 'true' : 'false');
  if (badge) {
    badge.className = 'badge ' + (closed ? 'b-warn' : 'b-ok');
    badge.textContent = closed ? '技术性闭站中' : '正常营业';
  }
  if (card) card.classList.toggle('is-closed', closed);
}
function toggleMaintClosedSwitch() {
  const inp = document.getElementById('set_site_maintenance_closed');
  if (!inp) return;
  inp.value = String(inp.value) === '1' ? '0' : '1';
  syncMaintSwitchUi();
}
async function loadSettingsTab() {
  const seq = ++SETTINGS_LOAD_SEQ;
  SETTINGS_LOADED = false;
  try {
    const [s, a] = await Promise.all([
      api('/__zy/admin/settings'),
      api('/__zy/admin/announcements'),
    ]);
    if (seq !== SETTINGS_LOAD_SEQ) return;
    for (const k of SETTINGS_KEYS) {
      if (k === 'gate_rules_json') {
        renderGateRules(s[k]);
        continue;
      }
      const el = document.getElementById('set_' + k);
      if (el && s[k] !== undefined) el.value = s[k];
    }
    const msgEl = document.getElementById('set_site_maintenance_message');
    if (msgEl && !String(msgEl.value || '').trim()) msgEl.value = DEFAULT_MAINT_MSG;
    const tag = document.getElementById('set_site_tagline');
    if (tag) tag.value = String((a && a.site_tagline != null ? a.site_tagline : s.site_tagline) || '');
    ANN_ITEMS = (Array.isArray(a && a.announcements) ? a.announcements : []).slice(0, ANN_MAX_ITEMS).map(annNormItem);
    /* 旧版单条文本公告：编辑器为空时导入为第 1 条，保存后迁移为图文公告 */
    const legacy = String(s.site_announcement || '').trim();
    ANN_LEGACY_SEEDED = !ANN_ITEMS.length && !!legacy;
    if (ANN_LEGACY_SEEDED) ANN_ITEMS.push(annNormItem({ text: legacy, enabled: true }));
    renderAnnouncementsEditor();
    syncMaintSwitchUi();
    SETTINGS_LOADED = true;
  } catch (e) { if (seq === SETTINGS_LOAD_SEQ) toast(e.message); }
}
async function saveSettings() {
  if (!SETTINGS_LOADED) { toast('站点设置尚未加载成功，请先刷新后再保存'); return; }
  const payload = {};
  for (const k of SETTINGS_KEYS) {
    if (k === 'gate_rules_json') {
      try { payload[k] = JSON.stringify(readGateRules()); }
      catch (e) { return toast(e.message); }
      continue;
    }
    const el = document.getElementById('set_' + k);
    if (k.startsWith('gate_') && el && el.maxLength > 0 && Array.from(el.value).length > el.maxLength) {
      el.focus();
      return toast(`${el.labels[0].textContent}最多 ${el.maxLength} 字`);
    }
    if (el) payload[k] = el.value;
  }
  /* 须在公告持久化之前读取：persistAnnouncementsNow 成功后会重置 ANN_LEGACY_SEEDED */
  const legacyEl = document.getElementById('set_site_announcement');
  if (legacyEl) payload.site_announcement = legacyEl.value;
  else if (ANN_LEGACY_SEEDED) payload.site_announcement = '';
  const secEl = document.getElementById('set_discord_client_secret');
  const sec = secEl ? secEl.value.trim() : '';
  if (sec) payload.discord_client_secret = sec;
  /* 先经单飞队列落公告（含标语，校验与空草稿过滤规则与自动保存完全一致），成功后再写常规设置 */
  const annOk = await persistAnnouncementsNow('');
  if (!annOk) return;
  try {
    await api('/__zy/admin/settings', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
    });
    ANN_LEGACY_SEEDED = false;
    if (secEl) secEl.value = '';
    toast('设置与公告已保存');
  } catch (e) { toast('保存失败: ' + e.message); }
}
initCsrf().then(() => {
  const qs = new URLSearchParams(location.search);
  const tab = qs.get('tab');
  const bound = qs.get('discord_bound') === '1';
  const err = qs.get('error');
  if (tab || bound || err) {
    try { history.replaceState({}, '', location.pathname + location.hash); } catch (e) {}
  }
  let target = tab ? (ADM_LEGACY_TABS[tab] || tab) : '';
  if (bound || target === 'admin-security') target = 'admin-security';
  if (target && target !== 'accounts' && ADM_TABS.includes(target) && document.getElementById('tab-' + target)) showTab(target);
  else loadAccountsTab();
  if (bound) toast('管理员 Discord 已成功绑定');
  else if (err) toast('操作未完成：' + err);
});
