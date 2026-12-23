/* ==================== 3. MODELS, LOTTERY & BUCKETS ==================== */
/* --- 摇号调控面板：pill 控件、开窗时刻编辑、可交互锅次卡片 --- */
const LOT_UI = { lot: null, editIdx: -1, seedOpen: new Set(), bonusOpen: false };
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
  el.value = String(Math.max(5, Math.min(180, (Number(el.value) || 30) + delta)));
  syncLotUi();
}
function lotClampSafety(ratio) {
  const n = Number(ratio);
  if (!Number.isFinite(n)) return 1;
  return Math.round(Math.max(0.1, Math.min(1, n)) * 100) / 100;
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
    if (pct) pct.value = String(Math.round(r * 100));
  }
  renderLotPills('safety');
}
function stepLotSafety(deltaPct) {
  const pct = Math.round(lotSafetyRatio() * 100) + Number(deltaPct || 0);
  setLotSafetyRatio(Math.max(10, Math.min(100, pct)) / 100, true);
}
function onLotSafetyPctInput(val) {
  const n = Number(val);
  if (String(val).trim() === '' || !Number.isFinite(n)) return;
  setLotSafetyRatio(Math.max(10, Math.min(100, n)) / 100, false);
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
function setLotTimes(arr) {
  const el = lotEl('lot_window_times_bjt');
  if (el) el.value = arr.join(',');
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
}
function editLotTime(i) { LOT_UI.editIdx = i; renderLotTimeChips(); }
function cancelLotTimeEdit() { LOT_UI.editIdx = -1; renderLotTimeChips(); }
function commitLotTime(i) {
  const inp = lotEl('lotTimeEdit');
  const v = lotNormTime(inp && inp.value);
  const ts = lotTimes();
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
  const last = lotNormTime(ts[ts.length - 1]) || '11:00';
  const h = (Number(last.slice(0, 2)) + 1) % 24;
  ts.push(String(h).padStart(2, '0') + ':' + last.slice(3));
  setLotTimes(ts);
  LOT_UI.editIdx = ts.length - 1;
  renderLotTimeChips();
}
function applyLotTimePreset(str) {
  setLotTimes(String(str).split(','));
  LOT_UI.editIdx = -1;
  renderLotTimeChips();
}

function syncLotUi() {
  const pct = lotEl('lot_safety_pct');
  if (pct && document.activeElement !== pct) pct.value = String(Math.round(lotSafetyRatio() * 100));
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

/* 今日摇号明细：按锅次分组的液态玻璃折叠卡片（当前开窗锅或最新一锅默认展开） */
const LOT_FOLD = { apps: new Map(), grants: new Map() };
function renderLotFoldList(hostId, kind, rows, openIdx, opts) {
  const host = document.getElementById(hostId);
  if (!host) return;
  if (!host.dataset.foldBound) {
    host.dataset.foldBound = '1';
    host.addEventListener('click', ev => {
      const head = ev.target.closest('.lot-fold-head');
      if (!head || !host.contains(head)) return;
      const card = head.closest('.lot-fold');
      const idx = Number(card.dataset.lotIdx);
      const open = !card.classList.contains('open');
      card.classList.toggle('open', open);
      head.setAttribute('aria-expanded', open ? 'true' : 'false');
      const body = card.querySelector('.lot-fold-body');
      if (body) body.hidden = !open;
      LOT_FOLD[kind].set(idx, open);
    });
  }
  if (!rows.length) {
    host.innerHTML = `<div class="muted tc lot-fold-empty">${escAttr(opts.empty)}</div>`;
    return;
  }
  const groups = new Map();
  rows.forEach(r => {
    const idx = Math.max(0, Number(r.window_idx) || 0);
    if (!groups.has(idx)) groups.set(idx, []);
    groups.get(idx).push(r);
  });
  /* 新锅在上：第 N 锅 … 第 1 锅，直发（window_idx = 0）垫底 */
  const keys = [...groups.keys()].sort((a, b) => (a === 0) - (b === 0) || b - a);
  const numbered = keys.filter(k => k > 0);
  const defIdx = (openIdx != null && groups.has(openIdx)) ? openIdx : (numbered.length ? numbered[0] : keys[0]);
  host.innerHTML = keys.map(idx => {
    const list = groups.get(idx);
    const memo = LOT_FOLD[kind];
    const open = memo.has(idx) ? memo.get(idx) : idx === defIdx;
    const label = idx > 0 ? `第${idx}锅` : '直发';
    const live = openIdx != null && idx === openIdx ? '<span class="badge b-primary">开窗中</span>' : '';
    return `<div class="lot-fold${open ? ' open' : ''}" data-lot-idx="${idx}">
      <button type="button" class="lot-fold-head" aria-expanded="${open ? 'true' : 'false'}">
        <svg class="ico lot-fold-chev" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>
        <span class="badge b-dim">${escAttr(label)}</span>${live}
        <span class="muted tnum lot-fold-stat">${escAttr(opts.stat(list))}</span>
      </button>
      <div class="lot-fold-body"${open ? '' : ' hidden'}><div class="lot-fold-scroll"><table>${opts.table(list)}</table></div></div>
    </div>`;
  }).join('');
}

function renderAdminLotteryPanel(lot) {
  if (!lot) return;
  const cfg = lot.config || {};
  document.getElementById('lot_window_times_bjt').value = cfg.window_times_bjt || '16:00,20:00,00:00,10:00';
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

  const apps = lot.today_applications || [];
  const grants = lot.today_grants || [];
  document.getElementById('lotActivityCounts').textContent = `${apps.length} 报名 · ${grants.length} 中签`;
  const appStMap = { pending: ['b-primary', '待开奖'], won: ['b-ok', '已中签'], lost: ['b-dim', '未中签'], cancelled: ['b-dim', '已撤回'], disqualified: ['b-err', '取消资格'] };
  const grantStMap = { active: ['b-ok', '生效中'], expired: ['b-dim', '已过期'], revoked: ['b-err', '已吊销'], returned: ['b-dim', '已退回'], exhausted: ['b-dim', '已用完'] };
  const lotName = x => String(x.global_name || x.username || '成员');
  const memberCell = x => admMemberHtml(x, lotName(x), 'lot-member');
  const openIdx = openW ? Number(openW.window_idx) : null;

  renderLotFoldList('lotAppsTable', 'apps', apps, openIdx, {
    empty: '今日暂无报名记录',
    stat: rows => {
      const people = new Set(rows.map(a => String(a.discord_id || a.user_id || a.username || lotName(a)))).size;
      const won = rows.filter(a => a.status === 'won').length;
      return `${people} 人报名 · ${won} 中签`;
    },
    table: rows => '<colgroup><col style="width:28%" /><col style="width:26%" /><col style="width:14%" /><col style="width:14%" /><col style="width:18%" /></colgroup>' +
      '<thead><tr><th class="tc">成员</th><th class="tc">模型</th><th class="tc">申请量</th><th class="tc">中签量</th><th class="tc">状态</th></tr></thead><tbody>' +
      rows.map(a => {
        const [cls, txt] = appStMap[a.status] || ['b-dim', String(a.status || '--')];
        return `<tr>
        <td class="tc">${memberCell(a)}</td>
        <td class="tc nowrap"><span class="badge b-primary mono">${escAttr(a.bucket_id || '--')}</span></td>
        <td class="tc tnum nowrap">${escAttr(Number(a.requested_quota) || 0)}</td>
        <td class="tc tnum nowrap"><b>${escAttr(Number(a.granted_quota) || 0)}</b></td>
        <td class="tc nowrap"><span class="badge ${cls}">${escAttr(txt)}</span></td>
      </tr>`;
      }).join('') + '</tbody>',
  });

  renderLotFoldList('lotGrantsTable', 'grants', grants, openIdx, {
    empty: '今日暂无饭票发放记录',
    stat: rows => {
      const people = new Set(rows.map(g => String(g.discord_id || g.user_id || g.username || lotName(g)))).size;
      const total = rows.reduce((n, g) => n + (Number(g.granted_quota) || 0), 0);
      return `${people} 人中签 · 共 ${total} 次`;
    },
    table: rows => '<colgroup><col style="width:24%" /><col style="width:24%" /><col style="width:14%" /><col style="width:11%" /><col style="width:12%" /><col style="width:15%" /></colgroup>' +
      '<thead><tr><th class="tc">成员</th><th class="tc">模型</th><th class="tc">已用 / 发放</th><th class="tc">退回</th><th class="tc">水字告警</th><th class="tc">状态</th></tr></thead><tbody>' +
      rows.map(g => {
        const [gCls, gTxt] = grantStMap[g.status] || ['b-dim', String(g.status || '--')];
        const junk = Number(g.junk_strikes) || 0;
        const expAt = Number(g.expires_at) > 0 ? gdFmtBjtMdHm(g.expires_at) : '';
        const expHtml = expAt ? `<div class="muted tnum" style="font-size:0.7rem;" title="北京时间到期">至 ${escAttr(expAt)}</div>` : '';
        return `<tr>
      <td class="tc">${memberCell(g)}</td>
      <td class="tc nowrap"><span class="badge b-primary mono">${escAttr(g.bucket_id || '--')}</span></td>
      <td class="tc tnum nowrap">${escAttr(Number(g.used_valid) || 0)} / ${escAttr(Number(g.granted_quota) || 0)}</td>
      <td class="tc tnum nowrap">${escAttr(Number(g.returned_quota) || 0)}</td>
      <td class="tc tnum nowrap">${junk > 0 ? `<span class="badge b-err">${junk}</span>` : '<span class="muted">0</span>'}</td>
      <td class="tc nowrap"><span class="badge ${gCls}">${escAttr(gTxt)}</span>${expHtml}</td>
    </tr>`;
      }).join('') + '</tbody>',
  });
}

async function saveLotteryConfig() {
  const payload = {
    enabled: true,
    window_times_bjt: document.getElementById('lot_window_times_bjt').value.trim(),
    window_minutes: Math.max(5, Math.min(180, Number(document.getElementById('lot_window_minutes').value) || 30)),
    pool_safety_ratio: lotSafetyRatio(),
  };
  try {
    const r = await api('/__zy/admin/lottery/config', {
      method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload)
    });
    toast('已保存摇号配置');
    if (r.activity) renderAdminLotteryPanel(r.activity);
    else loadModelsTab();
  } catch (e) { toast(e.message); }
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
    const hour = Number(gdBjtParts(new Date()).hour);
    tip.textContent = `预计到期：北京时间 ${Number.isFinite(hour) && hour >= 16 ? '明日' : '今日'} 16:00（跟随本周期重置）`;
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
  if (!discord_id || !bucket_id) return toast('请填写 Discord ID 并选择模型池');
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
      ? `有效期至本周期 16:00${at ? `（北京时间 ${at}）` : ''}`
      : `有效期 ${gdFmtDuration(duration_minutes)}（至北京时间 ${at || gdFmtBjtMdHm(Date.now() + duration_minutes * 60000)}）`;
    toast(`已向 ${discord_id} 直发 ${bucket_id} (${quota} 次) · ${expTxt}`);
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
    let poolText;
    if (lp) {
      const tot = Number(lp.daily_pool_total ?? (ov >= 0 ? ov : 0)) || 0;
      const rem = Number(lp.daily_pool_remaining ?? tot) || 0;
      const man = Number(lp.manual_reserved ?? lp.manual_reserved_quota ?? 0) || 0;
      poolText = man > 0 ? `今日上限 ${tot} · 余 ${rem}（直发占 ${man}）` : `今日上限 ${tot} · 余 ${rem}`;
    } else {
      poolText = ov >= 0 ? `每日总池 ${ov}（手动）` : '每日总池 自动 100%';
    }
    const patterns = (b.match_patterns || []).join(', ') || id;
    const on = id === BUCKET_SEL;
    const flag = FLAGSHIP_BUCKETS.includes(id) ? '<span class="badge b-primary">旗舰</span>' : '';
    return `<div class="kpi bucket-card${on ? ' selected' : ''}" data-bucket-id="${escAttr(id)}" tabindex="0" role="option" aria-selected="${on}" title="${escAttr(fullTitle + ' · 匹配 ' + patterns)}">
      <div class="lbl"><span class="kpi-title">${escAttr(shortTitle)}</span>${flag}</div>
      <div class="val">${escAttr(minC)}~${escAttr(maxC)}<span class="val-unit">次起申</span></div>
      <div class="kpi-sub">${escAttr(poolText)}</div>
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
