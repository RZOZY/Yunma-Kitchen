/* ==================== 3. MODELS, LOTTERY & BUCKETS ==================== */
/* --- 摇号调控面板：pill 控件、开窗时刻编辑、可交互锅次卡片 --- */
const LOT_UI = { lot: null, editIdx: -1, seedOpen: new Set(), bonusOpen: false, saving: false };
const LOT_FIELD = { minutes: 'lot_window_minutes', safety: 'lot_pool_safety_ratio' };
const LOT_PRESETS = {
  minutes: [[15, '15 分钟'], [30, '30 分钟'], [45, '45 分钟'], [60, '60 分钟']],
  safety: [[0.70, '70%'], [0.85, '85%'], [0.95, '95%'], [1.00, '100%']],
};
const LOT_ICON_CHECK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12 5 5 9-10"/></svg>';
function lotEl(id) { return document.getElementById(id); }

const FLAGSHIP_BUCKETS = ['pg-gemini-4-carbon', 'pg-gemini-4-neon', 'pg-gemini-3.1-pro-preview'];
function setLotPreset(key, val) {
  if (key === 'safety') { setLotSafetyRatio(val, true); return; }
  const el = lotEl(LOT_FIELD[key]);
  if (el) el.value = String(val);
  syncLotUi();
}
function stepLotMinutes(delta) {
  const el = lotEl('lot_window_minutes');
  if (!el) return;
  el.value = String(Math.max(1, Math.min(360, (Number(el.value) || 30) + delta)));
  syncLotUi();
}
function lotClampSafety(ratio) {
  const n = Number(ratio);
  if (!Number.isFinite(n)) return 1.0;
  return Math.max(0.1, Math.min(1.0, Math.round(n * 10000) / 10000));
}
function lotSafetyRatio() {
  const el = lotEl('lot_pool_safety_ratio');
  return lotClampSafety(el ? el.value : 1);
}
function setLotSafetyRatio(ratio, writePct) {
  const r = lotClampSafety(ratio);
  const el = lotEl('lot_pool_safety_ratio');
  if (el) el.value = String(r);
  if (writePct) {
    const pct = lotEl('lot_safety_pct');
    if (pct) pct.value = String(Number((r * 100).toFixed(2)));
  }
  renderLotPills('safety');
}
function stepLotSafety(deltaPct) {
  const currentRatio = lotSafetyRatio();
  const nextRatio = Math.max(0.1, Math.min(1.0, Math.round((currentRatio + Number(deltaPct || 0) / 100) * 10000) / 10000));
  setLotSafetyRatio(nextRatio, true);
}
function onLotSafetyPctInput(val) {
  const n = Number(val);
  if (String(val).trim() === '' || !Number.isFinite(n)) return;
  const clampedPct = Math.max(10, Math.min(100, Math.round(n * 100) / 100));
  setLotSafetyRatio(clampedPct / 100, false);
}
function syncLotSafetyPctDisplay() {
  const pct = lotEl('lot_safety_pct');
  if (pct) pct.value = String(Number((lotSafetyRatio() * 100).toFixed(2)));
}
function renderLotPills(key) {
  const host = lotEl('lotPills_' + key);
  const field = lotEl(LOT_FIELD[key]);
  if (!host || !field) return;
  const cur = Number(field.value);
  host.innerHTML = LOT_PRESETS[key].map(([v, label]) =>
    `<button type="button" class="lot-pill${Math.abs(cur - v) < 1e-6 ? ' active' : ''}" onclick="setLotPreset('${key}', ${v})">${label}</button>`
  ).join('');
}

function lotNormTime(v) {
  const m = String(v || '').trim().match(/^([0-9]{1,2}):([0-9]{2})/);
  if (!m) return '';
  const h = Math.min(23, Number(m[1]));
  const mi = Math.min(59, Number(m[2]));
  return String(h).padStart(2, '0') + ':' + String(mi).padStart(2, '0');
}
function lotTimes() {
  const el = lotEl('lot_window_times_bjt');
  return String((el && el.value) || '').split(',').map(t => t.trim()).filter(Boolean);
}
/* 后端按时刻升序编号锅次，此处同步去重排序，保证「第 N 锅」与实际一致 */
function setLotTimes(arr) {
  const el = lotEl('lot_window_times_bjt');
  if (el) el.value = [...new Set(arr.map(lotNormTime).filter(Boolean))].sort().join(',');
}
const LOT_DAILY_MAX = 8;
function lotTimeMinutes(t) { return Number(t.slice(0, 2)) * 60 + Number(t.slice(3)); }
function lotEvenTimes(count) {
  return Array.from({ length: count }, (_, i) => {
    const m = Math.floor(i * 1440 / count);
    return String(Math.floor(m / 60)).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0');
  });
}
/* 当前排期恰为 24 小时均分时返回锅数，否则返回 0 */
function lotEvenCount() {
  const ts = lotTimes();
  return ts.length >= 1 && ts.length <= LOT_DAILY_MAX && lotEvenTimes(ts.length).join(',') === ts.join(',') ? ts.length : 0;
}
function applyLotDaily(count) {
  const n = Math.max(1, Math.min(LOT_DAILY_MAX, Math.round(Number(count) || 1)));
  applyLotTimePreset(lotEvenTimes(n).join(','));
}
function renderLotDailyPills() {
  const cur = lotEvenCount();
  const host = lotEl('lotDailyPills');
  if (host) {
    host.innerHTML = Array.from({ length: LOT_DAILY_MAX }, (_, i) => i + 1).map(n =>
      `<button type="button" class="lot-pill${n === cur ? ' active' : ''}" aria-pressed="${n === cur}" onclick="applyLotDaily(${n})">${n} 锅</button>`
    ).join('');
  }
  const add = lotEl('lotAddTimeBtn');
  if (add) add.disabled = lotTimes().length >= LOT_DAILY_MAX;
  const hint = lotEl('lotCycleHint');
  if (!hint) return;
  const mins = lotTimes().map(lotTimeMinutes);
  if (!mins.length) { hint.textContent = ''; return; }
  const gaps = mins.map((m, i) => (i + 1 < mins.length ? mins[i + 1] : mins[0] + 1440) - m);
  const lo = Math.min(...gaps), hi = Math.max(...gaps);
  const span = hi - lo <= 1 ? `每锅约 <b>${gdFmtDuration(hi)}</b>` : `每锅 <b>${gdFmtDuration(lo)} ~ ${gdFmtDuration(hi)}</b>`;
  hint.innerHTML = `${cur ? `北京时间每日均分 <b>${cur}</b> 锅` : `自定义排期，每日 <b>${mins.length}</b> 锅`}，${span}。饭票用到下一锅开奖，届时余票全部收回并重新抽签。保存后立即生效，被移除锅次的报名会取消，因排班提前而缩短的饭票免审计。`;
}
function renderLotTimeChips() {
  const host = lotEl('lotTimeChips');
  if (!host) return;
  const ts = lotTimes();
  host.innerHTML = ts.map((t, i) => {
    if (LOT_UI.editIdx === i) {
      return `<span class="lot-chip editing"><span>第${i + 1}锅</span><input type="time" id="lotTimeEdit" value="${escAttr(lotNormTime(t) || '12:00')}" onkeydown="if(event.key==='Enter'){event.preventDefault();commitLotTime(${i});}else if(event.key==='Escape'){cancelLotTimeEdit();}" /><button type="button" class="lot-chip-x" title="确定" aria-label="确定" onclick="commitLotTime(${i})">${LOT_ICON_CHECK}</button></span>`;
    }
    const only = ts.length <= 1;
    return `<span class="lot-chip"><button type="button" class="lot-chip-main" title="点击修改开窗时刻" onclick="editLotTime(${i})">第${i + 1}锅 <b>${escAttr(t)}</b></button><button type="button" class="lot-chip-x" title="${only ? '至少保留一锅' : '移除该锅'}" aria-label="移除第${i + 1}锅" ${only ? 'disabled' : ''} onclick="removeLotTime(${i})">&times;</button></span>`;
  }).join('');
  if (LOT_UI.editIdx >= 0) {
    const inp = lotEl('lotTimeEdit');
    if (inp) inp.focus();
  }
  renderLotDailyPills();
}
function editLotTime(i) { LOT_UI.editIdx = i; renderLotTimeChips(); }
function cancelLotTimeEdit() { LOT_UI.editIdx = -1; renderLotTimeChips(); }
function commitLotTime(i) {
  const inp = lotEl('lotTimeEdit');
  const v = lotNormTime(inp && inp.value);
  const ts = lotTimes();
  if (v && ts.some((t, j) => j !== i && t === v)) { toast(`${v} 已有一锅，请换一个时刻`); return; }
  if (v && i >= 0 && i < ts.length) { ts[i] = v; setLotTimes(ts); }
  LOT_UI.editIdx = -1;
  renderLotTimeChips();
}
function removeLotTime(i) {
  const ts = lotTimes();
  if (ts.length <= 1) { toast('至少保留一锅'); return; }
  ts.splice(i, 1);
  setLotTimes(ts);
  LOT_UI.editIdx = -1;
  renderLotTimeChips();
}
function addLotTime() {
  const ts = lotTimes();
  if (ts.length >= LOT_DAILY_MAX) { toast(`每日最多 ${LOT_DAILY_MAX} 锅`); return; }
  const last = lotNormTime(ts[ts.length - 1]) || '11:00';
  let h = Number(last.slice(0, 2));
  let next;
  do {
    h = (h + 1) % 24;
    next = String(h).padStart(2, '0') + ':' + last.slice(3);
  } while (ts.includes(next));
  setLotTimes([...ts, next]);
  LOT_UI.editIdx = lotTimes().indexOf(next);
  renderLotTimeChips();
}
function applyLotTimePreset(str) {
  setLotTimes(String(str).split(','));
  LOT_UI.editIdx = -1;
  renderLotTimeChips();
}

function syncLotUi() {
  const pct = lotEl('lot_safety_pct');
  if (pct && document.activeElement !== pct) pct.value = String(Number((lotSafetyRatio() * 100).toFixed(2)));
  Object.keys(LOT_PRESETS).forEach(renderLotPills);
  renderLotTimeChips();
}

function toggleLotBonusPicker(force) {
  LOT_UI.bonusOpen = typeof force === 'boolean' ? force : !LOT_UI.bonusOpen;
  const pk = lotEl('lotBonusPicker');
  if (pk) pk.classList.toggle('hidden', !LOT_UI.bonusOpen);
  const btn = lotEl('lotBonusBtn');
  if (btn) btn.setAttribute('aria-expanded', LOT_UI.bonusOpen ? 'true' : 'false');
}

async function lotWindowAction(idx, action) {
  if (action === 'settle_now' && !confirm(`确认立即截止第 ${idx} 锅报名并执行公平加权开奖？`)) return;
  try {
    const r = await api(`/__zy/admin/lottery/windows/${encodeURIComponent(idx)}/action`, {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ action })
    });
    toast(r.message || (action === 'open_now' ? `已提前开放第 ${idx} 锅` : `第 ${idx} 锅已截止并完成开奖`));
    loadModelsTab();
  } catch (e) { toast(e.message); }
}
function toggleLotSeed(idx) {
  const key = String(idx);
  if (LOT_UI.seedOpen.has(key)) LOT_UI.seedOpen.delete(key); else LOT_UI.seedOpen.add(key);
  renderLotWindows();
}
function lotCopy(text, label) {
  const done = () => toast(label || '已复制');
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done).catch(() => toast('复制失败，请手动选择复制'));
  } else {
    toast('当前浏览器不支持自动复制，请手动选择复制');
  }
}
function renderLotWindows() {
  const grid = lotEl('lotAdminWindowsGrid');
  const lot = LOT_UI.lot;
  if (!grid || !lot) return;
  const wins = lot.windows || [];
  const apps = lot.today_applications || [];
  const grants = lot.today_grants || [];
  grid.innerHTML = wins.map(w => {
    const idx = Number(w.window_idx);
    const isOpen = w.state === 'open';
    const isSettled = Boolean(w.settled || w.state === 'settled');
    const stCls = isOpen ? 'b-primary' : (isSettled ? 'b-ok' : 'b-dim');
    const stTxt = isOpen ? '报名中' : (isSettled ? '已开奖' : '待开放');
    const title = w.is_bonus ? `加开锅 · ${w.label_bjt || ''}` : `第 ${idx} 锅 · ${w.label_bjt || ''}`;
    const sub = w.server_seed ? `种子 ${String(w.server_seed).slice(0, 10)}…` : (w.seed_hash ? `封印 ${String(w.seed_hash).slice(0, 10)}…` : '--');
    const expanded = isSettled && LOT_UI.seedOpen.has(String(idx));
    let act = '';
    if (isOpen) act = `<button type="button" class="btn btn-primary btn-sm" onclick="lotWindowAction(${idx}, 'settle_now')">立即截止开奖</button>`;
    else if (isSettled) act = `<button type="button" class="btn btn-ghost btn-sm" aria-expanded="${expanded}" onclick="toggleLotSeed(${idx})">${expanded ? '收起种子' : '开奖种子'}</button>`;
    else act = `<button type="button" class="btn btn-tonal btn-sm" onclick="lotWindowAction(${idx}, 'open_now')">立即提前开锅</button>`;
    let seedPanel = '';
    if (expanded) {
      const wApps = apps.filter(a => Number(a.window_idx) === idx);
      const applied = w.applied_count ?? w.applied ?? wApps.length;
      const won = w.won_count ?? w.won ?? wApps.filter(a => a.status === 'won').length;
      const granted = w.granted_total ?? w.granted ?? grants.filter(g => Number(g.window_idx) === idx).reduce((sum, g) => sum + Number(g.granted_quota || 0), 0);
      const row = (k, v, label) => v ? `<div class="lot-seed-row"><span class="k"><span>${k}</span><button type="button" class="lot-copy" data-v="${escAttr(v)}" onclick="lotCopy(this.dataset.v, '${label}')">复制</button></span><code class="mono">${escAttr(v)}</code></div>` : '';
      seedPanel = `<div class="lot-seed">
        ${row('公开种子 server_seed', w.server_seed || '', '已复制开奖种子')}
        ${row('种子封印 SHA-256', w.seed_hash || '', '已复制种子封印')}
        ${(!w.server_seed && !w.seed_hash) ? '<span class="muted" style="font-size:0.72rem;">本锅未返回种子数据</span>' : ''}
        <div class="lot-seed-sum">
          <div><b>${Number(applied) || 0}</b><span>报名</span></div>
          <div><b>${Number(won) || 0}</b><span>中签</span></div>
          <div><b>${Number(granted) || 0}</b><span>发放额度</span></div>
        </div>
      </div>`;
    }
    return `<div class="kpi lot-win${isOpen ? ' open' : ''}">
      <div class="lbl"><span class="kpi-title">${escAttr(title)}</span></div>
      <div class="val" style="font-size:0.95rem;"><span class="badge ${stCls}">${stTxt}</span></div>
      <div class="kpi-sub mono" title="${escAttr(w.server_seed || w.seed_hash || '')}">${escAttr(sub)}</div>
      <div class="kpi-act">${act}</div>
      ${seedPanel}
    </div>`;
  }).join('');
}

/* 今日摇号明细：服务端分页 + 勾选后底部浮动批量操作坞 */
const LOT_ITEMS = { kind: 'applications', bucket: '', status: '', source: '', q: '', page: 1, pageSize: 100, items: new Map(), sel: new Set(), busy: false, seq: 0 };
const LOT_APP_STATUSES = [['', '全部状态'], ['pending', '待开奖'], ['won', '已中签'], ['lost', '未中签'], ['cancelled', '已撤回']];
const LOT_GRANT_STATUSES = [['', '全部状态'], ['active', '生效中'], ['returned', '已退回'], ['revoked_admin', '管理员吊销'], ['revoked_junk', '水字吊销'], ['expired_reclaimed', '周期到点自动收回'], ['expired_upstream_exhausted', '上游耗尽免责'], ['expired', '已过期']];
const LOT_APP_BADGE = { pending: ['b-primary', '待开奖'], won: ['b-ok', '已中签'], lost: ['b-dim', '未中签'], cancelled: ['b-dim', '已撤回'], disqualified: ['b-err', '取消资格'] };
const LOT_GRANT_BADGE = { active: ['b-ok', '生效中'], returned: ['b-dim', '已退回'], revoked_admin: ['b-err', '管理员吊销'], revoked_junk: ['b-err', '水字吊销'], revoked: ['b-err', '已吊销'], expired_reclaimed: ['b-dim', '周期到点自动收回'], expired_upstream_exhausted: ['b-ok', '上游耗尽免责'], expired: ['b-dim', '已过期'], exhausted: ['b-dim', '已用完'] };

function lotItemsIsGrants() { return LOT_ITEMS.kind === 'grants'; }
/* 统一走 admDisplayName：display_name 优先，且对所有候选值做原始 ID 清洗 */
const lotName = x => admDisplayName(x);

function syncLotItemsStatusOptions() {
  const grants = lotItemsIsGrants();
  const st = document.getElementById('lotItemsStatus');
  if (st) {
    const list = grants ? LOT_GRANT_STATUSES : LOT_APP_STATUSES;
    if (!list.some(([v]) => v === LOT_ITEMS.status)) LOT_ITEMS.status = '';
    st.innerHTML = list.map(([v, t]) => `<option value="${escAttr(v)}">${escAttr(t)}</option>`).join('');
    st.value = LOT_ITEMS.status;
  }
  const src = document.getElementById('lotItemsSource');
  if (src) {
    src.classList.toggle('hidden', !grants);
    if (!grants) LOT_ITEMS.source = '';
    src.value = LOT_ITEMS.source;
  }
  const bk = document.getElementById('lotItemsBucket');
  const buckets = window._BUCKETS || [];
  if (bk && bk.options.length <= 1 && buckets.length) {
    bk.innerHTML = '<option value="">全部模型池</option>' + buckets.map(b =>
      `<option value="${escAttr(b.id)}">${escAttr(b.display_name || b.id)}</option>`).join('');
    bk.value = LOT_ITEMS.bucket;
  }
  document.querySelectorAll('#lotItemsKindSeg [data-lot-kind]').forEach(b => {
    const on = b.getAttribute('data-lot-kind') === LOT_ITEMS.kind;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
}

function lotItemsCountsText(summary) {
  const s = summary || {};
  const list = lotItemsIsGrants() ? LOT_GRANT_STATUSES : LOT_APP_STATUSES;
  const badge = lotItemsIsGrants() ? LOT_GRANT_BADGE : LOT_APP_BADGE;
  const parts = [`共 ${Number(s.total) || 0} 条`];
  const seen = new Set();
  list.forEach(([v, t]) => {
    if (!v) return;
    seen.add(v);
    const n = Number(s[v]) || 0;
    if (n > 0) parts.push(`${t} ${n}`);
  });
  Object.keys(s).forEach(k => {
    if (k === 'total' || seen.has(k)) return;
    const n = Number(s[k]) || 0;
    if (n > 0) parts.push(`${(badge[k] || [null, k])[1]} ${n}`);
  });
  return parts.join(' · ');
}

function lotItemRowHtml(it) {
  const id = String(it.id);
  const on = LOT_ITEMS.sel.has(id);
  const nm = lotName(it);
  const grants = lotItemsIsGrants();
  const [cls, txt] = (grants ? LOT_GRANT_BADGE : LOT_APP_BADGE)[it.status] || ['b-dim', String(it.status || '--')];
  let amount;
  let extra = '';
  if (grants) {
    const ret = Number(it.returned_quota) || 0;
    const rec = Number(it.reclaimed_quota) || 0;
    amount = `${escAttr(Number(it.used_valid) || 0)} / <b>${escAttr(Number(it.granted_quota) || 0)}</b>` +
      (ret > 0 ? `<div class="muted tnum" style="font-size:0.7rem;">退 ${escAttr(ret)}</div>` : '') +
      (rec > 0 ? `<div class="muted tnum" style="font-size:0.7rem;">收回 ${escAttr(rec)}</div>` : '');
    const expAt = Number(it.expires_at) > 0 ? gdFmtBjtMdHm(it.expires_at) : '';
    if (expAt) extra = `<div class="muted tnum" style="font-size:0.7rem;" title="北京时间到期">至 ${escAttr(expAt)}</div>`;
    if (it.is_manual) extra += '<div class="muted" style="font-size:0.7rem;">手动直发</div>';
  } else {
    amount = `${escAttr(Number(it.requested_quota) || 0)} / <b>${escAttr(Number(it.granted_quota) || 0)}</b>`;
  }
  return `<tr class="lot-item-row${on ? ' selected' : ''}" data-lot-id="${escAttr(id)}">
    <td><input type="checkbox" class="lot-item-cb" data-lot-id="${escAttr(id)}" aria-label="选择该行"${on ? ' checked' : ''} /></td>
    <td>${admMemberHtml(it, nm, 'lot-member')}</td>
    <td class="nowrap"><span class="badge b-primary mono">${escAttr(it.bucket_id || '--')}</span></td>
    <td class="tnum nowrap">${amount}</td>
    <td class="nowrap"><span class="badge ${cls}">${escAttr(txt)}</span>${extra}</td>
  </tr>`;
}

function renderLotItemsTable(msg) {
  const table = document.getElementById('lotItemsTable');
  if (!table) return;
  const grants = lotItemsIsGrants();
  const head = `<colgroup><col style="width:6%" /><col style="width:32%" /><col style="width:24%" /><col style="width:18%" /><col style="width:20%" /></colgroup>
    <thead><tr><th><input type="checkbox" id="lotItemsSelectAll" aria-label="全选本页" /></th><th>成员</th><th>模型池</th><th>${grants ? '已用 / 发放' : '申请 / 中签'}</th><th>状态</th></tr></thead>`;
  const rows = [...LOT_ITEMS.items.values()];
  const empty = msg || (grants ? '暂无符合条件的饭票记录' : '暂无符合条件的报名记录');
  table.innerHTML = head + '<tbody>' + (rows.length ? rows.map(lotItemRowHtml).join('')
    : `<tr><td colspan="5" class="muted tc" style="padding:16px 0;">${escAttr(empty)}</td></tr>`) + '</tbody>';
  syncLotItemsDock();
}

function syncLotItemsDock() {
  const n = LOT_ITEMS.sel.size;
  const dock = document.getElementById('lotItemsDock');
  if (dock) dock.classList.toggle('hidden', n === 0);
  const txt = document.getElementById('lotItemsSelText');
  if (txt) txt.textContent = `已选 ${n} 项`;
  const grants = lotItemsIsGrants();
  const show = { revoke_grants: grants, cancel_applications: !grants, compensate_direct: true };
  document.querySelectorAll('#lotItemsDock [data-lot-act]').forEach(b => {
    const act = b.getAttribute('data-lot-act');
    b.classList.toggle('hidden', !show[act]);
    b.disabled = LOT_ITEMS.busy;
  });
  document.querySelectorAll('#lotItemsTable tr.lot-item-row[data-lot-id]').forEach(tr => {
    const on = LOT_ITEMS.sel.has(tr.getAttribute('data-lot-id'));
    tr.classList.toggle('selected', on);
    const cb = tr.querySelector('.lot-item-cb');
    if (cb) cb.checked = on;
  });
  const all = document.getElementById('lotItemsSelectAll');
  if (all) {
    const total = LOT_ITEMS.items.size;
    all.checked = total > 0 && n >= total;
    all.indeterminate = n > 0 && n < total;
    all.disabled = total === 0;
  }
}

function lotItemsClearSel() {
  LOT_ITEMS.sel.clear();
  syncLotItemsDock();
}

async function loadLotteryItems(page) {
  if (Number.isInteger(page) && page >= 1) LOT_ITEMS.page = page;
  const seq = ++LOT_ITEMS.seq;
  const url = `/__zy/admin/lottery/items?kind=${LOT_ITEMS.kind}&bucket_id=${encodeURIComponent(LOT_ITEMS.bucket)}&status=${encodeURIComponent(LOT_ITEMS.status)}&source=${encodeURIComponent(LOT_ITEMS.source)}&q=${encodeURIComponent(LOT_ITEMS.q)}&page=${LOT_ITEMS.page}&page_size=${LOT_ITEMS.pageSize}`;
  try {
    const r = await api(url);
    if (seq !== LOT_ITEMS.seq) return;
    const items = Array.isArray(r && r.items) ? r.items : [];
    LOT_ITEMS.items = new Map(items.map(it => [String(it.id), it]));
    [...LOT_ITEMS.sel].forEach(id => { if (!LOT_ITEMS.items.has(id)) LOT_ITEMS.sel.delete(id); });
    const cnt = document.getElementById('lotActivityCounts');
    if (cnt) cnt.textContent = lotItemsCountsText(r && r.summary);
    const meta = admPageMeta(r && r.pagination, LOT_ITEMS.pageSize);
    LOT_ITEMS.page = meta.page;
    renderLotItemsTable();
    renderAdmPager('lotItemsPager', 'lotItems', meta, pg => loadLotteryItems(pg));
  } catch (e) {
    if (seq !== LOT_ITEMS.seq) return;
    LOT_ITEMS.items = new Map();
    LOT_ITEMS.sel.clear();
    const cnt = document.getElementById('lotActivityCounts');
    if (cnt) cnt.textContent = '读取失败';
    renderLotItemsTable('明细读取失败：' + (e && e.message ? e.message : '未知错误'));
    const pager = document.getElementById('lotItemsPager');
    if (pager) pager.innerHTML = '';
    toast(e && e.message ? e.message : '明细读取失败');
  }
}

async function lotItemsBatch(action) {
  if (LOT_ITEMS.busy) return;
  const picked = [...LOT_ITEMS.sel].map(id => LOT_ITEMS.items.get(id)).filter(Boolean);
  if (!picked.length) return toast('请先勾选明细记录');
  const grants = lotItemsIsGrants();
  let ids = [];
  let body = null;
  let okText = '';
  if (action === 'revoke_grants') {
    if (!grants) return toast('请切换到已发饭票后再吊销');
    ids = picked.filter(it => it.status === 'active').map(it => String(it.id));
    if (!ids.length) return toast('所选饭票中没有生效中的记录');
    if (!confirm(`确认吊销 ${ids.length} 张生效中的饭票？未用额度将退回且豁免审计。`)) return;
    body = { action: 'revoke_grants', ids, exempt_audit: true };
    okText = `已吊销 ${ids.length} 张饭票`;
  } else if (action === 'cancel_applications') {
    if (grants) return toast('请切换到报名队列后再取消');
    ids = picked.filter(it => it.status === 'pending').map(it => String(it.id));
    if (!ids.length) return toast('所选报名中没有待开奖的记录');
    if (!confirm(`确认取消 ${ids.length} 条待开奖报名？`)) return;
    body = { action: 'cancel_applications', ids };
    okText = `已取消 ${ids.length} 条报名`;
  } else if (action === 'compensate_direct') {
    const eligible = grants ? picked : picked.filter(it => it.status === 'won' || it.status === 'lost');
    ids = eligible.map(it => String(it.id));
    if (!ids.length) return toast('所选报名中没有已中签或未中签的记录');
    const buckets = window._BUCKETS || [];
    const defBucket = String(eligible[0].bucket_id || (buckets[0] && buckets[0].id) || '');
    const hint = buckets.length ? `\n可用：${buckets.map(b => b.id).join(', ')}` : '';
    const bRaw = prompt(`为 ${ids.length} 项补发直发票，请输入模型池 ID：${hint}`, defBucket);
    if (bRaw == null) return;
    const bucket_id = bRaw.trim();
    if (!bucket_id) return toast('模型池不能为空');
    if (buckets.length && !buckets.some(b => String(b.id) === bucket_id)) return toast('模型池不存在：' + bucket_id);
    const qRaw = prompt('每人补发额度（次数，1 ~ 10000）：', '10');
    if (qRaw == null) return;
    const quota = Number(String(qRaw).trim());
    if (!Number.isInteger(quota) || quota < 1 || quota > 10000) return toast('额度需为 1 ~ 10000 的整数');
    if (!confirm(`确认向 ${ids.length} 项补发 ${bucket_id} 直发票，每人 ${quota} 次？`)) return;
    body = { action: 'compensate_direct', ids, kind: LOT_ITEMS.kind, bucket_id, quota };
    okText = `已补发 ${ids.length} 张直发票`;
  } else {
    return;
  }
  LOT_ITEMS.busy = true;
  syncLotItemsDock();
  try {
    const r = await admPostJson('/__zy/admin/lottery/batch', body);
    toast(admBatchSummary(r, ids.length, okText));
    LOT_ITEMS.sel.clear();
  } catch (e) {
    toast(e && e.message ? e.message : '批量操作失败');
  } finally {
    LOT_ITEMS.busy = false;
  }
  loadLotteryItems();
}

function onLotItemsFilter(key, val) {
  if (!['bucket', 'status', 'source'].includes(key)) return;
  LOT_ITEMS[key] = String(val || '');
  LOT_ITEMS.sel.clear();
  loadLotteryItems(1);
}
let _lotItemsSearchTimer = null;
function onLotItemsSearch(val) {
  clearTimeout(_lotItemsSearchTimer);
  _lotItemsSearchTimer = setTimeout(() => {
    LOT_ITEMS.q = String(val || '').trim();
    LOT_ITEMS.sel.clear();
    loadLotteryItems(1);
  }, 300);
}

/* 视图为异步注入片段，统一用 document 级事件委托 */
(function bindLotItems() {
  document.addEventListener('click', e => {
    const t = e.target && e.target.closest ? e.target : null;
    if (!t) return;
    const seg = t.closest('#lotItemsKindSeg [data-lot-kind]');
    if (seg) {
      const kind = seg.getAttribute('data-lot-kind') === 'grants' ? 'grants' : 'applications';
      if (kind === LOT_ITEMS.kind) return;
      LOT_ITEMS.kind = kind;
      LOT_ITEMS.status = '';
      LOT_ITEMS.source = '';
      LOT_ITEMS.sel.clear();
      LOT_ITEMS.items = new Map();
      /* 立即清空旧明细与批量坞，避免切换期间旧行与新类型错位 */
      const tbl = document.getElementById('lotItemsTable');
      if (tbl) tbl.innerHTML = '<tr><td colspan="5" class="muted tc">加载中...</td></tr>';
      const dock = document.getElementById('lotItemsDock');
      if (dock) dock.classList.add('hidden');
      syncLotItemsStatusOptions();
      loadLotteryItems(1);
      return;
    }
    const row = t.closest('#lotItemsTable tr.lot-item-row[data-lot-id]');
    if (row && !t.closest('input, a, button, label')) {
      const id = row.getAttribute('data-lot-id');
      if (LOT_ITEMS.sel.has(id)) LOT_ITEMS.sel.delete(id); else LOT_ITEMS.sel.add(id);
      syncLotItemsDock();
    }
  });
  document.addEventListener('change', e => {
    const t = e.target;
    if (!t) return;
    if (t.id === 'lotItemsSelectAll') {
      if (t.checked) LOT_ITEMS.items.forEach((_, id) => LOT_ITEMS.sel.add(id));
      else LOT_ITEMS.sel.clear();
      syncLotItemsDock();
      return;
    }
    if (t.classList && t.classList.contains('lot-item-cb')) {
      const id = t.getAttribute('data-lot-id');
      if (t.checked) LOT_ITEMS.sel.add(id); else LOT_ITEMS.sel.delete(id);
      syncLotItemsDock();
    }
  });
})();

function renderAdminLotteryPanel(lot) {
  if (!lot) return;
  const cfg = lot.config || {};
  setLotTimes(String(cfg.window_times_bjt || '16:00,20:00,00:00,10:00').split(','));
  document.getElementById('lot_window_minutes').value = cfg.window_minutes ?? 30;
  document.getElementById('lot_pool_safety_ratio').value = String(lotClampSafety(cfg.pool_safety_ratio ?? 1.0));
  LOT_UI.lot = lot;
  LOT_UI.editIdx = -1;
  syncLotUi();

  const openW = lot.current_open_window;
  const nextW = lot.next_window;
  const settleBtn = document.getElementById('lotSettleBtn');
  const settleHint = document.getElementById('lotSettleHint');
  if (settleBtn) {
    settleBtn.disabled = !openW;
    settleBtn.title = openW ? `提前截止第 ${openW.window_idx} 锅并立即开奖` : '当前无正在报名的锅次';
  }
  if (settleHint) settleHint.classList.toggle('hidden', Boolean(openW));
  const statusSummary = document.getElementById('lotAdminStatusSummary');
  if (statusSummary) statusSummary.textContent = openW
    ? `当前开窗：第 ${openW.window_idx} 锅 (${openW.label_bjt}) · 剩余 ${Math.ceil((openW.remaining_seconds || 0) / 60)} 分钟`
    : (nextW ? `下一锅：第 ${nextW.window_idx} 锅 (${nextW.label_bjt})` : `今日全部已开奖 (北京时间 ${lot.bjt_date || fmtBjtDate()})`);

  renderLotWindows();
}

async function saveLotteryConfig() {
  if (LOT_UI.saving) return;
  if (!LOT_UI.lot) { toast('排班配置尚未加载成功，请先刷新后再保存'); return; }
  /* 时刻输入框还开着时先提交，避免漏存；重复时刻会留在编辑态 */
  if (LOT_UI.editIdx >= 0) {
    commitLotTime(LOT_UI.editIdx);
    if (LOT_UI.editIdx >= 0) return;
  }
  const times = lotTimes();
  if (!times.length || times.length > LOT_DAILY_MAX) { toast(`每日锅数须为 1 ~ ${LOT_DAILY_MAX}`); return; }
  const payload = {
    enabled: true,
    window_times_bjt: times.join(','),
    window_minutes: Math.max(1, Math.min(360, Number(document.getElementById('lot_window_minutes').value) || 30)),
    pool_safety_ratio: lotSafetyRatio(),
  };
  const daily = lotEvenCount();
  if (daily) payload.daily_window_count = daily;
  const btn = lotEl('lotCfgSaveBtn');
  LOT_UI.saving = true;
  if (btn) btn.disabled = true;
  try {
    const r = await api('/__zy/admin/lottery/config', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
    });
    toast(`已保存排班配置：每日 ${times.length} 锅`);
    if (r.activity) renderAdminLotteryPanel(r.activity);
    else loadModelsTab();
  } catch (e) { toast(e.message); }
  finally {
    LOT_UI.saving = false;
    if (btn) btn.disabled = false;
  }
}

async function openBonusLotteryWindow(mins) {
  const duration_minutes = Math.max(5, Math.min(180, Number(mins) || 30));
  toggleLotBonusPicker(false);
  try {
    const r = await api('/__zy/admin/lottery/bonus-window', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ duration_minutes, label: '临时加开' })
    });
    toast(r.message || `已临时加开 ${duration_minutes} 分钟摇号窗口`);
    loadModelsTab();
  } catch (e) { toast(e.message); }
}

async function settleLotteryNow() {
  const btn = document.getElementById('lotSettleBtn');
  if (btn && btn.disabled) { toast('当前无正在报名的锅次'); return; }
  if (!confirm('确认提前截止当前开窗并立即执行公平加权开奖？')) return;
  try {
    const r = await api('/__zy/admin/lottery/settle-now', { method: 'POST' });
    toast(r.message || '已提前截止并完成开奖');
    loadModelsTab();
  } catch (e) { toast(e.message); }
}

/* --- 手动直发：有效期（本周期 / 预设时长 / 自定义） --- */
const GD_MAX_MINUTES = 10080;
const GD_EXP = { mode: 'cycle', val: '0', unit: 'm' };
function gdBjtParts(date) {
  const out = {};
  try {
    new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
      .formatToParts(date).forEach(p => { out[p.type] = p.value; });
  } catch (e) {}
  if (out.hour === '24') out.hour = '00';
  return out;
}
function gdFmtBjtMdHm(ts) {
  const n = Number(ts || 0);
  if (!n) return '';
  const p = gdBjtParts(new Date(n > 1e12 ? n : n * 1000));
  return p.month ? `${p.month}-${p.day} ${p.hour}:${p.minute}` : '';
}
function gdFmtDuration(min) {
  const m = Math.round(Number(min) || 0);
  const h = Math.floor(m / 60), r = m % 60;
  if (!h) return `${m} 分钟`;
  return r ? `${h} 小时 ${r} 分钟` : `${h} 小时`;
}
/* 返回 { mode, minutes, error }：cycle 为 0 分钟；custom 校验 1..10080 */
function gdReadExpire() {
  if (GD_EXP.mode !== 'custom') return { mode: 'cycle', minutes: 0, error: '' };
  let minutes;
  if (GD_EXP.val === 'custom') {
    const inp = document.getElementById('gdCustomVal');
    const raw = Number(inp ? inp.value : 0);
    minutes = Math.round(raw * (GD_EXP.unit === 'h' ? 60 : 1));
  } else {
    minutes = Math.round(Number(GD_EXP.val) || 0);
  }
  if (!Number.isFinite(minutes) || minutes < 1 || minutes > GD_MAX_MINUTES) {
    return { mode: 'custom', minutes, error: `有效期需在 1 ~ ${GD_MAX_MINUTES} 分钟（最长 7 天）之间` };
  }
  return { mode: 'custom', minutes, error: '' };
}
function updateGdExpireUi() {
  document.querySelectorAll('#gdExpirePills .gd-exp-pill').forEach(b => {
    const on = b.getAttribute('data-exp-mode') === GD_EXP.mode && String(b.getAttribute('data-exp-val')) === String(GD_EXP.val);
    b.classList.toggle('active', on);
    b.setAttribute('aria-pressed', on ? 'true' : 'false');
  });
  const isCustom = GD_EXP.mode === 'custom' && GD_EXP.val === 'custom';
  const row = document.getElementById('gdCustomRow');
  if (row) { row.classList.toggle('hidden', !isCustom); row.style.display = isCustom ? 'flex' : 'none'; }
  document.querySelectorAll('#gdUnitSeg [data-unit]').forEach(b => {
    const on = b.getAttribute('data-unit') === GD_EXP.unit;
    b.classList.toggle('active', on);
    b.setAttribute('aria-pressed', on ? 'true' : 'false');
  });
  const inp = document.getElementById('gdCustomVal');
  if (inp) inp.max = String(GD_EXP.unit === 'h' ? GD_MAX_MINUTES / 60 : GD_MAX_MINUTES);
  const tip = document.getElementById('gdExpireTip');
  if (!tip) return;
  const ex = gdReadExpire();
  if (ex.mode === 'cycle') {
    const end = Number(LOT_UI.lot && LOT_UI.lot.next_regular_end_ts) || 0;
    tip.textContent = end * 1000 > Date.now()
      ? `预计到期：北京时间 ${gdFmtBjtMdHm(end)}（下一常规锅开奖时自动收回）`
      : '预计到期：下一常规锅开奖时自动收回';
  } else if (ex.error) {
    tip.textContent = ex.error;
  } else {
    tip.textContent = `预计到期：北京时间 ${gdFmtBjtMdHm(Date.now() + ex.minutes * 60000)}（${gdFmtDuration(ex.minutes)}后）`;
  }
}
function gdResetExpire() {
  GD_EXP.mode = 'cycle';
  GD_EXP.val = '0';
  GD_EXP.unit = 'm';
  const inp = document.getElementById('gdCustomVal');
  if (inp) inp.value = '30';
  updateGdExpireUi();
}
/* 弹窗为异步注入的视图片段，统一用 document 级事件委托 */
(function bindGdExpire() {
  document.addEventListener('click', e => {
    const t = e.target && e.target.closest ? e.target : null;
    if (!t) return;
    const pill = t.closest('#gdExpirePills .gd-exp-pill');
    if (pill) {
      GD_EXP.mode = pill.getAttribute('data-exp-mode') === 'custom' ? 'custom' : 'cycle';
      GD_EXP.val = String(pill.getAttribute('data-exp-val') || '0');
      updateGdExpireUi();
      if (GD_EXP.val === 'custom') { const inp = document.getElementById('gdCustomVal'); if (inp) inp.focus(); }
      return;
    }
    const unit = t.closest('#gdUnitSeg [data-unit]');
    if (unit) {
      const next = unit.getAttribute('data-unit') === 'h' ? 'h' : 'm';
      if (next === GD_EXP.unit) return;
      const inp = document.getElementById('gdCustomVal');
      const v = Number(inp && inp.value);
      /* 切换单位时尽量保持总时长不变（无法整除时取整） */
      if (inp && Number.isFinite(v) && v > 0) inp.value = String(next === 'h' ? Math.max(1, Math.round(v / 60)) : Math.round(v * 60));
      GD_EXP.unit = next;
      updateGdExpireUi();
    }
  });
  const onVal = e => { if (e.target && e.target.id === 'gdCustomVal') updateGdExpireUi(); };
  document.addEventListener('input', onVal);
  document.addEventListener('change', onVal);
})();

function openGrantDirectModal() {
  const sel = document.getElementById('gdBucketId');
  const gdList = (window._BUCKETS || []).length ? window._BUCKETS : FLAGSHIP_BUCKETS.map(id => ({ id }));
  sel.innerHTML = gdList.map(b =>
    `<option value="${escAttr(b.id)}">${escAttr(b.display_name || b.id)}</option>`
  ).join('');
  document.getElementById('gdDiscordId').value = '';
  document.getElementById('gdQuota').value = '20';
  gdResetExpire();
  openModal('modalGrantDirect');
}

async function submitGrantDirect() {
  const discord_id = document.getElementById('gdDiscordId').value.trim();
  const bucket_id = document.getElementById('gdBucketId').value;
  const quota = Number(document.getElementById('gdQuota').value || 20);
  if (!discord_id || !bucket_id) return toast('请填写目标成员并选择模型池');
  const ex = gdReadExpire();
  if (ex.error) { updateGdExpireUi(); return toast(ex.error); }
  const expire_mode = ex.mode;
  const duration_minutes = ex.mode === 'custom' ? ex.minutes : 0;
  try {
    const r = await api('/__zy/admin/lottery/grant-direct', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ discord_id, bucket_id, quota, expire_mode, duration_minutes })
    });
    const g = (r && (r.grant || r)) || {};
    const at = gdFmtBjtMdHm(g.expires_at || (r && r.expires_at));
    const expTxt = expire_mode === 'cycle'
      ? `有效至下一锅开奖${at ? `（北京时间 ${at}）` : ''}`
      : `有效期 ${gdFmtDuration(duration_minutes)}（至北京时间 ${at || gdFmtBjtMdHm(Date.now() + duration_minutes * 60000)}）`;
    const targetDisplay = admClean(r && r.display_name) || admClean(r && r.handle) || admClean(g && g.display_name) || admClean(g && g.handle) || (discord_id && !ADM_RAW_ID_RE.test(discord_id) ? discord_id : '') || '目标成员';
    toast('已向 ' + targetDisplay + ' 直发 ' + bucket_id + ' (' + quota + ' 次) · ' + expTxt);
    closeModal('modalGrantDirect');
    loadModelsTab();
    if (typeof loadKeysTab === 'function') loadKeysTab();
  } catch (e) { toast(e.message); }
}

/* --- 模型池卡片：默认选中首个，点选切换 + 右上角编辑 --- */
let BUCKET_SEL = '';
function sortFlagshipFirst(list) {
  const arr = Array.isArray(list) ? list.slice() : [];
  const rank = id => { const i = FLAGSHIP_BUCKETS.indexOf(String(id || '')); return i < 0 ? FLAGSHIP_BUCKETS.length : i; };
  return arr.map((b, i) => ({ b, i })).sort((x, y) => (rank(x.b.id) - rank(y.b.id)) || (x.i - y.i)).map(x => x.b);
}
function renderBucketsGrid() {
  const grid = document.getElementById('bucketsGrid');
  if (!grid) return;
  const buckets = window._BUCKETS || [];
  const lotPoolMap = window._LOT_POOL_MAP || {};
  if (!BUCKET_SEL || !buckets.some(b => String(b.id) === BUCKET_SEL)) BUCKET_SEL = buckets.length ? String(buckets[0].id) : '';
  grid.innerHTML = buckets.map(b => {
    const id = String(b.id || '');
    const fullTitle = b.display_name || id;
    const shortTitle = shortBucketTitle(b.display_name, id);
    const minC = b.min_claim ?? 10;
    const maxC = b.max_claim ?? 30;
    const ov = b.daily_pool_override ?? -1;
    const lp = lotPoolMap[id] || null;
    let poolText = '';
    let commitText = '';
    if (lp) {
      const tot = Number(lp.daily_pool_total ?? (ov >= 0 ? ov : 0)) || 0;
      const rem = Number(lp.remaining ?? lp.daily_pool_remaining ?? tot) || 0;
      const effRem = lp.effective_remaining != null ? Number(lp.effective_remaining) : rem;
      const committed = Number(lp.outstanding_committed ?? (Number(lp.active_reserved_slots || 0) + Number(lp.idle_unspent_grants || 0))) || 0;
      const inFlight = Number(lp.active_reserved_slots || 0);
      const idleUnspent = Number(lp.idle_unspent_grants || 0);
      const man = Number(lp.manual_reserved ?? lp.manual_reserved_quota ?? 0) || 0;

      if (effRem < rem) {
        poolText = `有效余 ${effRem} 次 · 次数余 ${rem}（上限 ${tot}）`;
      } else {
        poolText = `有效余 ${effRem} 次 · 上限 ${tot} 次`;
      }
      if (committed > 0) {
        commitText = `已承诺在途 ${committed} 票（在途 ${inFlight} · 未用 ${idleUnspent}）`;
      } else if (man > 0) {
        commitText = `直发预留 ${man} 次`;
      }
    } else {
      poolText = ov >= 0 ? `每日总池 ${ov}（手动）` : '每日总池 自动 100%';
    }
    const patterns = (b.match_patterns || []).join(', ') || id;
    const on = id === BUCKET_SEL;
    const flag = FLAGSHIP_BUCKETS.includes(id) ? '<span class="badge b-primary">旗舰</span>' : '';
    return `<div class="kpi bucket-card${on ? ' selected' : ''}" data-bucket-id="${escAttr(id)}" tabindex="0" role="option" aria-selected="${on}" title="${escAttr(fullTitle + ' · 匹配 ' + patterns)}">
      <div class="lbl"><span class="kpi-title">${escAttr(shortTitle)}</span>${flag}</div>
      <div class="val">${escAttr(minC)}~${escAttr(maxC)}<span class="val-unit">次起申</span></div>
      <div class="kpi-sub" style="font-weight:600;">${escAttr(poolText)}</div>
      ${commitText ? `<div class="kpi-sub muted tnum" style="font-size:0.73rem;">${escAttr(commitText)}</div>` : ''}
      <div class="kpi-sub mono">${escAttr(id)}</div>
    </div>`;
  }).join('') || '<div class="muted tc" style="grid-column:1/-1;padding:12px 0;">暂无模型池</div>';
  syncBucketActionBar();
}
function syncBucketActionBar() {
  const b = (window._BUCKETS || []).find(x => String(x.id) === BUCKET_SEL) || null;
  document.querySelectorAll('#bucketsGrid .bucket-card[data-bucket-id]').forEach(el => {
    const on = !!b && el.getAttribute('data-bucket-id') === BUCKET_SEL;
    el.classList.toggle('selected', on);
    el.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  const btn = document.getElementById('bucketEditBtn');
  if (btn) btn.disabled = !b;
}
function editSelectedBucket() {
  const b = (window._BUCKETS || []).find(x => String(x.id) === BUCKET_SEL);
  if (b) editBucket(b);
}
(function bindBucketsGrid() {
  const grid = document.getElementById('bucketsGrid');
  if (!grid) return;
  const pick = el => {
    const id = el.getAttribute('data-bucket-id') || '';
    if (id) BUCKET_SEL = id;
    syncBucketActionBar();
  };
  grid.addEventListener('click', e => {
    const el = e.target && e.target.closest ? e.target.closest('.bucket-card[data-bucket-id]') : null;
    if (el) pick(el);
  });
  grid.addEventListener('keydown', e => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const el = e.target && e.target.closest ? e.target.closest('.bucket-card[data-bucket-id]') : null;
    if (el && e.target === el) { e.preventDefault(); pick(el); }
  });
})();

async function loadModelsTab(refresh = false) {
  try {
    const [d, lotRes] = await Promise.all([
      api(refresh === true ? '/__zy/admin/tier-reference?refresh=1' : '/__zy/admin/tier-reference'),
      api('/__zy/admin/lottery/overview').catch(() => null),
    ]);
    window._BUCKETS = d.buckets || [];
    renderAdminLotteryPanel(lotRes);
    const lotPoolMap = {};
    if (lotRes && Array.isArray(lotRes.pools)) {
      lotRes.pools.forEach(p => { if (p && p.id) lotPoolMap[p.id] = p; });
    }
    window._BUCKETS = sortFlagshipFirst(window._BUCKETS);
    window._LOT_POOL_MAP = lotPoolMap;
    renderBucketsGrid();

    const cntBadge = document.getElementById('liveModelCountBadge');
    if (d.live_model_count > 0) {
      cntBadge.textContent = `AI Studio 实时同步 (${d.live_model_count} 个在线模型)`;
      cntBadge.className = 'badge b-primary';
    } else {
      cntBadge.textContent = '配置基准表';
      cntBadge.className = 'badge b-dim';
    }
    window._TIER_REF_DATA = d;
    renderTierQuotaPanel(d);
    syncLotItemsStatusOptions();
    loadLotteryItems();
  } catch (e) { toast(e.message); }
}
let _TQ_TIER = 'pro';
let _TQ_EXPANDED = new Set();
function setTierRefTab(tier) {
  _TQ_TIER = ['free', 'pro', 'ultra'].includes(tier) ? tier : 'pro';
  [['tqSegFree', 'free'], ['tqSegPro', 'pro'], ['tqSegUltra', 'ultra']].forEach(([id, k]) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.classList.toggle('active', k === _TQ_TIER);
    el.setAttribute('aria-selected', k === _TQ_TIER ? 'true' : 'false');
  });
  if (window._TIER_REF_DATA) renderTierQuotaPanel(window._TIER_REF_DATA);
}
function toggleTqExpand(id) {
  if (_TQ_EXPANDED.has(id)) _TQ_EXPANDED.delete(id);
  else _TQ_EXPANDED.add(id);
  if (window._TIER_REF_DATA) renderTierQuotaPanel(window._TIER_REF_DATA);
}
function fmtTierQuotaVal(r, tier) {
  const obj = r && r.tiers && (r.tiers[tier] ?? r.tiers[tier.toUpperCase()] ?? r.tiers[tier[0].toUpperCase() + tier.slice(1)]);
  if (obj != null) {
    if (typeof obj === 'object') {
      if (obj.supported === false) return { text: '不可用', na: true };
      const lim = obj.limit ?? obj.requests ?? obj.daily_requests;
      const tok = obj.token_limit ?? obj.tokens ?? obj.daily_tokens;
      if (lim == null && tok == null) {
        const s = String(obj.text || obj.label || '').trim();
        return s ? { text: s, na: s === '—' || s === '-' || s === '不可用' } : { text: '未知', na: true };
      }
      const parts = [];
      if (lim != null) parts.push(`次数 ${Number(lim).toLocaleString()}`);
      if (tok != null) parts.push(`Token ${Number(tok).toLocaleString()}`);
      return { text: parts.join(' · '), na: false };
    }
    const s = String(obj).trim();
    if (!s || s === '—' || s === '-') return { text: '不可用', na: true };
    return { text: s, na: false };
  }
  const raw = String((r && r[tier]) ?? '').trim();
  if (!raw || raw === '—' || raw === '-') return { text: '不可用', na: true };
  if (/未知|unknown/i.test(raw)) return { text: '未知', na: true };
  const m = raw.match(/(\d+)\s*次\s*\/\s*([\d.]+\s*[KMGT]?)\s*tok/i);
  if (m) return { text: `次数 ${m[1]} · Token ${m[2]}`, na: false };
  return { text: raw, na: false };
}
function renderTierQuotaPanel(d) {
  const rows = (d && Array.isArray(d.reference_rows)) ? d.reference_rows : [];
  const cntEl = document.getElementById('tqPoolStat');
  const subEl = document.getElementById('tqSubHead');
  const listEl = document.getElementById('tierRefTable');
  if (listEl && !listEl.dataset.tqBound) {
    listEl.dataset.tqBound = '1';
    listEl.addEventListener('click', ev => {
      const btn = ev.target.closest('.tq-row-btn[data-tq-id]');
      if (btn && listEl.contains(btn)) toggleTqExpand(btn.dataset.tqId);
    });
  }
  const tierLabel = _TQ_TIER === 'ultra' ? 'Ultra' : (_TQ_TIER === 'free' ? 'Free' : 'Pro');
  const rawCounts = (d && d.account_tier_counts) || {};
  const totals = (window._ACC_MATRIX && window._ACC_MATRIX.pool_totals) || {};
  const parts = [];
  for (const [k, label] of [['ultra', 'Ultra'], ['pro', 'Pro'], ['free', 'Free']]) {
    const n = Number(rawCounts[k] ?? rawCounts[label] ?? rawCounts[k.toUpperCase()] ?? 0);
    if (n > 0) parts.push(`${label} ×${n}`);
  }
  if (cntEl) cntEl.textContent = parts.length ? `当前号池：${parts.join(' · ')}` : '当前号池：暂无启用账号';
  if (subEl) subEl.textContent = `${tierLabel} · ${rows.length} 个模型`;
  if (!listEl) return;
  if (!rows.length) {
    listEl.innerHTML = `<div class="muted tc" style="padding:18px 10px;">暂无模型配额基准</div>`;
    return;
  }
  listEl.innerHTML = rows.map(r => {
    const id = String(r.model_id || r.family || '');
    const exp = _TQ_EXPANDED.has(id);
    const cur = fmtTierQuotaVal(r, _TQ_TIER);
    const fVal = fmtTierQuotaVal(r, 'free').text;
    const pVal = fmtTierQuotaVal(r, 'pro').text;
    const uVal = fmtTierQuotaVal(r, 'ultra').text;
    const dotCls = r.live_discovered === false ? 'tq-dot off' : 'tq-dot';
    const rawId = String(id || '').replace(/^pg-/, '');
    const accPt = totals[id] || totals[rawId] || null;
    const lotPt = (window._LOT_POOL_MAP && (window._LOT_POOL_MAP[id] || window._LOT_POOL_MAP['pg-' + id])) || null;
    let dualInfo = '';
    const eff = accPt?.effective_remaining ?? lotPt?.effective_remaining ?? accPt?.remaining ?? lotPt?.remaining ?? null;
    const tokU = accPt ? (accPt.tokens_used != null ? accPt.tokens_used : accPt.token_used) : null;
    const tokL = accPt ? accPt.token_limit : null;
    const tokStr = (tokL != null && tokL > 0) ? ` · Token ${fmtTok(tokU || 0)}/${fmtTok(tokL)}` : '';
    const commVal = (lotPt && lotPt.outstanding_committed != null) ? lotPt.outstanding_committed : (accPt && accPt.outstanding_committed != null ? accPt.outstanding_committed : null);
    const commStr = (commVal != null) ? ` · 在途承诺 ${commVal} 票` : '';
    const slotVal = (lotPt && lotPt.active_reserved_slots != null) ? ` · 物理槽位 ${lotPt.active_reserved_slots}` : '';
    const idleVal = (lotPt && lotPt.idle_unspent_grants != null) ? ` · 闲置未用 ${lotPt.idle_unspent_grants} 票` : '';
    if (eff != null) {
      dualInfo = `<span>号池双木桶：<b>有效余 ${escHtml(eff)} 次${escHtml(tokStr)}${escHtml(commStr)}${escHtml(slotVal)}${escHtml(idleVal)}</b></span>`;
    }
    return `<div class="tq-item${exp ? ' expanded' : ''}">
      <button type="button" class="tq-row-btn" data-tq-id="${escAttr(id)}" aria-expanded="${exp ? 'true' : 'false'}">
        <div class="tq-main">
          <div class="tq-name-line">
            <span class="${dotCls}" title="${r.live_discovered === false ? '未在线发现' : '在线'}"></span>
            <span class="tq-name mono" title="${escAttr(id)}">${escAttr(id)}</span>
          </div>
          <div class="tq-val${cur.na ? ' na' : ''}">${escAttr(cur.text)}</div>
        </div>
        <svg class="tq-arrow" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 18 6-6-6-6"/></svg>
      </button>
      <div class="tq-detail">
        <div class="tq-meta-line">
          <span>思考档位：<b>${escAttr(r.thinking_levels || '--')}</b></span>
          ${dualInfo}
          ${r.upstream_id ? `<span>上游 ID：<b class="mono">${escAttr(r.upstream_id)}</b></span>` : ''}
          ${r.min_tier ? `<span>最低门槛：<b>${escAttr(r.min_tier)}</b></span>` : ''}
        </div>
        <div class="tq-tier-grid">
          <div class="tq-tier-box"><div class="k">Free</div><div class="v">${escAttr(fVal)}</div></div>
          <div class="tq-tier-box"><div class="k">Pro</div><div class="v">${escAttr(pVal)}</div></div>
          <div class="tq-tier-box"><div class="k">Ultra</div><div class="v">${escAttr(uVal)}</div></div>
        </div>
      </div>
    </div>`;
  }).join('');
}
function editBucket(b) {
  document.getElementById('bkId').value = b.id || '';
  document.getElementById('bkName').value = b.display_name || '';
  document.getElementById('bkMinClaim').value = b.min_claim ?? 10;
  document.getElementById('bkMaxClaim').value = b.max_claim ?? 30;
  document.getElementById('bkPoolOverride').value = b.daily_pool_override ?? -1;
  document.getElementById('bkLimit').value = b.default_daily_limit ?? 25;
  document.getElementById('bkPatterns').value = (b.match_patterns || []).join(', ');
  openModal('modalBucket');
}
async function saveBucket() {
  const id = document.getElementById('bkId').value.trim();
  const display_name = document.getElementById('bkName').value.trim() || id;
  const min_claim = Math.max(1, Number(document.getElementById('bkMinClaim').value || 10));
  const max_claim = Math.max(min_claim, Number(document.getElementById('bkMaxClaim').value || 30));
  const daily_pool_override = Number(document.getElementById('bkPoolOverride').value ?? -1);
  const default_daily_limit = Number(document.getElementById('bkLimit').value);
  const match_patterns = document.getElementById('bkPatterns').value.split(',').map(s => s.trim()).filter(Boolean);
  if (!id) return toast('请输入桶 ID');
  try {
    await api('/__zy/admin/buckets', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ id, display_name, min_claim, max_claim, daily_pool_override, default_daily_limit, match_patterns })
    });
    toast('已更新模型池 ' + id);
    closeModal('modalBucket');
    loadModelsTab();
  } catch (e) { toast(e.message); }
}

/* 0ms 预渲染：不等网络返回即渲染开窗时长 / 投放比例胶囊与默认开窗时刻芯片 */
syncLotUi();
