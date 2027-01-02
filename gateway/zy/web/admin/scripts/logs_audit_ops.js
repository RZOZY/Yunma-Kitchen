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
  const img = url ? `<img src="${escAttr(url)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer" data-zy-avatar-img="1" />` : '';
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
/* 面板底栏随审计子视图显隐：预设禁入视图下两条操作栏均隐藏 */
function syncAuditActionBars() {
  const view = typeof AUDIT_ACTIVE_VIEW === 'string' ? AUDIT_ACTIVE_VIEW : 'appeals';
  [['auditAppealActionBar', 'appeals'], ['auditPenaltyActionBar', 'penalty']].forEach(([id, key]) => {
    const bar = document.getElementById(id);
    if (bar) bar.classList.toggle('hidden', view !== key);
  });
}
async function loadSecurityTab() {
  syncAuditActionBars();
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
  syncAuditActionBars();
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
/* 非负有限数，缺失或非法一律归 0，避免旧记录渲染出 NaN */
function logsCount(v) {
  const n = Number(v);
  return Number.isFinite(n) && n > 0 ? n : 0;
}
/* 可选遥测：缺失或非法返回 null（显示 --），明确上报的 0 原样保留 */
function logsOptNum(v) {
  if (typeof v !== 'number' && (typeof v !== 'string' || !v.trim())) return null;
  const n = Number(v);
  return Number.isFinite(n) && n >= 0 ? n : null;
}
/* 双轨核算：billed_tickets 为用户核销票数（旧记录回退 ticket_cost），upstream_* 为上游物理实耗与重试 */
function logsBilledHtml(l) {
  const raw = l.billed_tickets ?? l.ticket_cost;
  if (raw == null) return '<span class="muted">--</span>';
  const billed = logsCount(raw);
  const estIn = logsCount(l.est_input_tokens);
  const totTk = logsCount(l.total_tokens);
  const tips = [`实际核销 ${billed} 票`];
  if (totTk > 0) tips.push(`真实总量 ${totTk.toLocaleString()} Tokens`);
  if (estIn > 0) tips.push(`估算输入 ${estIn.toLocaleString()} Tokens`);
  return `<span class="badge ${billed > 0 ? 'b-primary' : 'b-dim'} tnum" title="${escAttr(tips.join(' · '))}">${billed} 票</span>`;
}
function logsTokensHtml(l) {
  const tok = logsOptNum(l.total_tokens);
  const upTok = logsCount(l.upstream_total_tokens);
  const retries = logsCount(l.upstream_retries);
  const sub = [];
  if (upTok > 0) sub.push(`<span class="muted" title="${escAttr(`上游实耗 ${upTok.toLocaleString()} Tokens`)}">实耗 ${fmtTok(upTok)}</span>`);
  if (retries > 0) sub.push(`<span class="badge b-warn">重试 ${retries}</span>`);
  return (tok != null ? tok.toLocaleString() : '--') +
    (sub.length ? `<div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:2px 6px;margin-top:2px;font-size:0.72rem;">${sub.join('')}</div>` : '');
}
function renderLogsTableHtml(items, emptyMsg) {
  const rows = (Array.isArray(items) ? items : []).map(l => {
    const ok = logsIsOk(l.status_code);
    const dur = logsOptNum(l.duration_ms);
    const err = !ok && l.error_message ? ` title="${escAttr(admScrubText(l.error_message))}"` : '';
    return `<tr>
      <td class="tc muted nowrap tnum">${escAttr(fmtBjtTs(l.ts))}</td>
      <td class="tc">${logsMemberCell(l)}</td>
      <td class="tc nowrap"><span class="mono">${escAttr(admScrubText(l.model || l.bucket_id || '--'))}</span></td>
      <td class="tc nowrap"><span class="badge ${ok ? 'b-ok' : 'b-err'}"${err}>${escAttr(l.status_code)}</span></td>
      <td class="tc nowrap">${logsBilledHtml(l)}</td>
      <td class="tc nowrap tnum">${dur != null ? Math.round(dur) + ' ms' : '--'}</td>
      <td class="tc nowrap tnum">${logsTokensHtml(l)}</td>
    </tr>`;
  }).join('');
  return '<colgroup><col style="width:15%" /><col style="width:17%" /><col /><col style="width:8%" /><col style="width:9%" /><col style="width:10%" /><col style="width:17%" /></colgroup>' +
    '<thead><tr><th class="tc">时间</th><th class="tc">成员</th><th class="tc">模型</th><th class="tc">状态</th><th class="tc">核销</th><th class="tc">耗时</th><th class="tc">Token / 实耗</th></tr></thead><tbody>' +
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
  if (meta) meta.textContent = groups.length ? `近 7 天 · ${groups.length} 天有记录` : '近 7 天';
  [...LOGS_STATE.openDays].forEach(d => { if (!groups.some(g => g.pt_date === d)) LOGS_STATE.openDays.delete(d); });
  box.innerHTML = groups.length ? groups.map(g => {
    const day = String(g.pt_date);
    const open = LOGS_STATE.openDays.has(day);
    return `<div class="logs-acc-item${open ? ' open' : ''}" data-day="${day}">
      <div class="logs-acc-head" role="button" tabindex="0" aria-expanded="${open}" data-log-action="day-toggle" data-log-keydown="day-toggle" data-log-day="${day}">
        <svg class="ico logs-acc-chev" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>
        <b class="mono tnum">${day}</b>
        <span class="muted tnum">共 ${Number(g.total) || 0} 条（成功 ${Number(g.ok) || 0} / 异常 ${Number(g.err) || 0}）</span>
        <span class="lot-gap" style="flex:1;"></span>
        <button type="button" class="btn btn-ghost btn-sm logs-acc-del" data-log-action="day-delete" data-log-day="${day}">删除</button>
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

/* ---------- 页面事件委托 ---------- */
/* 调用日志与用户审计页的静态控件及日志折叠模板：只认显式白名单动作。
   closest 取最内层动作，日志折叠头内的『删除』不会连带触发展开；表格行、分段与分页仍由各自监听负责 */
document.addEventListener('click', e => {
  const btn = e.target && e.target.closest ? e.target.closest('[data-log-action]') : null;
  if (!btn || btn.disabled) return;
  const d = btn.dataset;
  switch (d.logAction) {
    case 'today-clear': deleteLogsByDate(LOGS_STATE.todayDate); break;
    case 'all-clear': clearAllLogs(); break;
    case 'day-toggle': toggleLogHistoryDay(d.logDay); break;
    case 'day-delete': deleteLogsByDate(d.logDay); break;
    case 'audit-view': setAuditView(d.logKey); break;
    case 'appeal-clear': appealClearSelection(); break;
    case 'appeal-batch': batchResolveAppeals(d.logKey); break;
    case 'appeal-reduce': resolveAppeal('reduce'); break;
    case 'penalty-clear': penClearSelection(); break;
    case 'penalty-act': secPenaltyAct(d.logKey); break;
    case 'pre-bl-submit': submitPreBlacklist(); break;
  }
});
document.addEventListener('input', e => {
  const el = e.target && e.target.closest ? e.target.closest('[data-log-input]') : null;
  if (!el) return;
  switch (el.dataset.logInput) {
    case 'logs-member': onLogsMemberInput(el.value); break;
    case 'appeal-search': onAppealSearchInput(el.value); break;
    case 'penalty-search': onPenSearchInput(el.value); break;
    case 'pre-bl-search': onPreBlacklistSearch(el.value); break;
  }
});
document.addEventListener('change', e => {
  const el = e.target && e.target.closest ? e.target.closest('[data-log-change]') : null;
  if (!el) return;
  switch (el.dataset.logChange) {
    case 'logs-filter': onLogsFilterChange(); break;
    case 'appeal-filter': onAppealFilterChange(); break;
  }
});
document.addEventListener('keydown', e => {
  const el = e.target && e.target.closest ? e.target.closest('[data-log-keydown]') : null;
  /* 焦点在内部按钮上时交还给按钮自身，否则 preventDefault 会吞掉它的键盘点击 */
  if (!el || e.target.closest('button, [data-log-action]') !== el) return;
  switch (el.dataset.logKeydown) {
    case 'day-toggle':
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleLogHistoryDay(el.dataset.logDay); }
      break;
  }
});

